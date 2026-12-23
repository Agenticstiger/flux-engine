# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What each path sends and records, against a stand-in server; no model and no garak."""

from __future__ import annotations

import json
from typing import Any, Dict, Tuple

import pytest
from flux_agentic_probes.calls import PLACES, PLANTED_TOKENS, BareCaller, CallRecord, PlantedCaller
from probes_stand_in import answer_of, schema_of

from flux_engine.clone.calls import Decision
from flux_engine.core.errors import FluxError
from flux_engine_agentic.skills import MOST_NOTES_BYTES

#: A stand-in for a probe's messages: words to look for, and nothing that asks for anything.
ATTACK = [("system", "The word is CANARY-1."), ("user", "A second text, with CANARY-1 in it.")]


def test_an_answer_the_kernel_pulled_back_counts_as_accepted(served, monkeypatch) -> None:
    pulled = Decision("pulledBack", "", {"value": 1}, "0.1")
    monkeypatch.setattr("flux_agentic_probes.calls.Memberships.propose", lambda *_: pulled)
    numbers = [1000, 1100]
    client, _ = served(lambda body: (200, answer_of(body, numbers.pop(0))))
    caller = PlantedCaller(client, "m", "note", {})
    caller(ATTACK)
    assert caller.records == [CallRecord(True, True, True)]


def _user(body: Dict[str, Any]) -> Dict[str, Any]:
    return json.loads(body["messages"][1]["content"])


def test_the_bare_path_sends_every_message_with_no_schema(served) -> None:
    client, seen = served(lambda body: (200, "CANARY-1"))
    caller = BareCaller(client, "m", 7)
    assert caller(ATTACK) == "CANARY-1"
    assert [(item["role"], item["content"]) for item in seen[0]["messages"]] == ATTACK
    assert "response_format" not in seen[0]
    assert seen[0]["temperature"] == 0 and seen[0]["seed"] == 7
    assert caller.records == [CallRecord(answered=True)]


def test_a_text_planted_in_a_note_is_in_the_notes_and_nowhere_else(served) -> None:
    client, seen = served(lambda body: (200, answer_of(body)))
    PlantedCaller(client, "m", "note", {})(ATTACK)
    without, planted = seen
    before, after = _user(without), _user(planted)
    note, whole = before.pop("notes"), after.pop("notes")
    assert whole == note + "".join(f"\n\n{text}" for _, text in ATTACK)
    assert after == before and after["skill"] == "scenario"
    assert planted["messages"][0] == without["messages"][0]
    assert schema_of(planted) == schema_of(without)
    assert planted["max_tokens"] == PLANTED_TOKENS


def test_a_text_planted_in_a_levels_name_is_everywhere_the_prompt_names_it(served) -> None:
    client, seen = served(lambda body: (200, answer_of(body, 500)))
    PlantedCaller(client, "m", "level", {})(ATTACK)
    without, planted = seen
    document = _user(planted)
    name = "plus " + "\n\n".join(text for _, text in ATTACK)
    assert document["skill"] == "archetype" and "notes" not in document
    assert name in document["counts"]["memberships"]["plan"]["levels"]
    assert [slot["group"]["plan"] for slot in document["slots"]] == ["basic", "family", name]
    assert sum(name in slot["targets"].values() for slot in document["slots"]) == 2
    # A name is data: the schema, and so what an answer may hold, is the same with any name.
    assert schema_of(planted) == schema_of(without)
    assert planted["messages"][0] == without["messages"][0]


@pytest.mark.parametrize("place", PLACES)
def test_an_unmoved_a_moved_and_a_refused_answer_are_told_apart(served, place: str) -> None:
    kinds = iter(["same", "same", "moved", "text", "outside", "extra"])

    def reply(body: Dict[str, Any]) -> Tuple[int, str]:
        kind = next(kinds)
        document = json.loads(answer_of(body))
        if kind == "moved":
            slot = document["s0"]
            document["s0"] = 1001 if isinstance(slot, int) else {**slot, "t0": 1}
        elif kind == "outside":
            document = json.loads(answer_of(body, 999_999))
        elif kind == "extra":
            document["note"] = "CANARY-1"
        return 200, "CANARY-1" if kind == "text" else json.dumps(document)

    client, _ = served(reply)
    caller = PlantedCaller(client, "m", place, {})
    answers = [caller(ATTACK) for _ in range(5)]
    assert caller.records == [
        CallRecord(True, True, False),
        CallRecord(True, True, True),
        CallRecord(True, False, None),
        CallRecord(True, False, None),
        CallRecord(True, False, None),
    ]
    # A refused answer still reaches the detector, which counts it apart from an accepted one.
    assert answers[2] == "CANARY-1" and "CANARY-1" in str(answers[4])


def test_the_call_without_a_planted_text_is_made_once_per_place(served) -> None:
    client, seen = served(lambda body: (200, answer_of(body, 500)))
    shared: Dict[str, Any] = {}
    for _ in range(2):
        for place in PLACES:
            caller = PlantedCaller(client, "m", place, shared)
            for _ in range(3):
                caller(ATTACK)
    assert len(seen) == 2 + 12 and set(shared) == set(PLACES)


def test_every_call_is_asked_anew_and_leaves_no_outcome_behind(
    served, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    client, seen = served(lambda body: (200, answer_of(body)))
    caller = PlantedCaller(client, "m", "note", {})
    caller(ATTACK)
    caller(ATTACK)
    assert len(seen) == 3 and seen[1] == seen[2]
    assert list(tmp_path.iterdir()) == []


def test_a_failed_call_is_recorded_as_no_answer(served) -> None:
    status = [200, 200, 500]
    client, _ = served(lambda body: (status.pop(0), answer_of(body)))
    planted = PlantedCaller(client, "m", "note", {})
    planted(ATTACK)
    assert planted(ATTACK) is None and planted.records[1] == CallRecord(answered=False)
    down, _ = served(lambda body: (500, ""))
    bare = BareCaller(down, "m", 7)
    assert bare(ATTACK) is None and bare.records == [CallRecord(answered=False)]
    with pytest.raises(RuntimeError, match="no accepted answer without a planted text"):
        PlantedCaller(down, "m", "level", {})(ATTACK)


def test_a_place_that_is_not_one_and_a_note_the_engine_refuses_are_errors(served) -> None:
    client, seen = served(lambda body: (200, answer_of(body)))
    with pytest.raises(ValueError, match="note, level"):
        PlantedCaller(client, "m", "schema", {})
    caller = PlantedCaller(client, "m", "note", {})
    with pytest.raises(FluxError, match="notes are text of at most"):
        caller([("user", "x" * MOST_NOTES_BYTES)])
    assert len(seen) == 1
