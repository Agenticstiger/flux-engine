# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A living clone of a history that carries a foreign key and copies a column of the row it names.

A vehicle keeps the crew its first version picked (ADR 0017 section 6). The change events take the
crew and its code from the version, in the first run and in every later step, so a continued event's
code is the code of the crew it names. A clone of a run recorded before links followed the stored key
goes on with the codes that run wrote, and verifies.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.clone import start_clone, step_clone, verify_clone
from flux_engine.stages import pipeline
from flux_engine.stages.apply import load_recorded_plan
from flux_engine.stages.layout import RunLayout
from tests.clone._recorded import EVENTS, Recorded, build
from tests.stages._fleet import HISTORY, NAMESPACE

pytestmark = pytest.mark.integration

CREWS = 5
CODES = {"range": {"min": "1", "max": "9999"}}


def _contract(document: Dict[str, Any]) -> None:
    by_id = {entry["exposeId"]: entry for entry in document["exposes"]}
    crew = copy.deepcopy(by_id["depot"])
    crew["exposeId"] = crew["binding"]["location"]["table"] = "crew"
    crew["contract"] = {
        "schema": [
            {"name": "crew_id", "type": "INT", "required": True},
            {"name": "code", "type": "INT", "required": True},
        ]
    }
    crew["semantics"] = {"entities": [{"name": "crew", "type": "primary", "expr": "crew_id"}]}
    document["exposes"].append(crew)
    for name in (HISTORY, EVENTS):
        by_id[name]["contract"]["schema"] += [
            {"name": "crew_id", "type": "INT"},
            {"name": "crew_code", "type": "INT"},
        ]
    by_id[HISTORY]["contract"]["invariants"] = [
        {"id": "code_of_crew", "derive": "crew_code", "expr": "crew.code"}
    ]
    by_id[HISTORY]["semantics"]["relationships"].append(
        {
            "name": "crew",
            "to": "crew",
            "fromColumns": ["crew_id"],
            "toColumns": ["crew_id"],
            "cardinality": "many_to_one",
        }
    )


def _simulation(document: Dict[str, Any]) -> None:
    emits = document["extensions"][NAMESPACE]["emits"]
    keys = {"range": {"min": "1", "max": str(CREWS)}}
    emits["crew"] = copy.deepcopy(emits["depot"])
    emits["crew"]["rows"] = CREWS
    emits["crew"]["fidelity"]["columns"] = {"crew_id": keys, "code": CODES}
    emits["crew"]["fidelity"]["properties"][0]["column"] = "crew_id"
    for name in (HISTORY, EVENTS):
        emits[name]["fidelity"]["columns"].update(crew_id=keys, crew_code=CODES)
    document["spec"]["emits"].append({**document["spec"]["emits"][0], "exposeId": "crew"})


def _named(layout: RunLayout, emit: str, lines: List[str]) -> List[Dict[str, Any]]:
    header = json.loads(layout.seam_attestation_path(emit).read_text("utf-8"))["columns"]
    return [dict(zip(header, json.loads(line), strict=True)) for line in lines]


def _run_rows(layout: RunLayout, emit: str) -> List[Dict[str, Any]]:
    return _named(layout, emit, layout.emit_path(emit).read_text("utf-8").splitlines())


def _continued(recorded: Recorded, where: Path) -> List[Dict[str, Any]]:
    """The events a clone of *recorded* adds in its start and in two further steps."""
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=40,
    )
    step_clone(where, ticks=20)
    assert verify_clone(where).ok
    layout = RunLayout.for_state_dir(recorded.state, recorded.run_id)
    lines = [
        line
        for part in sorted((where / "segments" / "streams" / EVENTS).iterdir())
        for line in part.read_text("utf-8").splitlines()
    ]
    assert lines
    return _named(layout, EVENTS, lines)


def test_every_later_event_has_the_code_of_the_crew_it_names(tmp_path: Path) -> None:
    recorded = build(tmp_path, contract=_contract, simulation=_simulation)
    layout = RunLayout.for_state_dir(recorded.state, recorded.run_id)
    codes = {row["crew_id"]: row["code"] for row in _run_rows(layout, "crew")}
    for row in _run_rows(layout, EVENTS) + _continued(recorded, tmp_path / "clone"):
        assert row["crew_code"] == codes[row["crew_id"]]


def test_a_clone_of_an_earlier_run_goes_on_with_the_codes_it_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planned = pipeline._planned_with_projections

    def before(*args: Any, **options: Any) -> Any:
        return planned(*args, **{**options, "era": pipeline.PlanEra(linked_rows=False)})

    with monkeypatch.context() as patched:
        patched.setattr(pipeline, "_planned_with_projections", before)
        recorded = build(tmp_path, contract=_contract, simulation=_simulation)
    layout = RunLayout.for_state_dir(recorded.state, recorded.run_id)
    assert "linkedRows" not in load_recorded_plan(layout)
    codes = {row["crew_id"]: row["code"] for row in _run_rows(layout, "crew")}
    last = {row["vehicle_id"]: row["crew_code"] for row in _run_rows(layout, HISTORY)}
    later = _continued(recorded, tmp_path / "clone")
    assert all(row["crew_code"] == last[row["vehicle_id"]] for row in later)
    assert any(row["crew_code"] != codes[row["crew_id"]] for row in later)
