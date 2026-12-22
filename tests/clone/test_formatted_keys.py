# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A living clone over identifiers that follow a format (ADR 0030, KERNEL-SPEC-2 section 6.4).

A format's values are dealt over the rows genesis has, so a clone cannot make another one. A
history whose natural key follows a format needs none: its entities have their keys from genesis,
and every continued row names one of them. A stream whose own key follows a format is refused.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.clone.run import start_clone
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.plan import plan
from tests.stages._fleet import HISTORY, NAMESPACE

from ._recorded import EVENTS, build, prepare

pytestmark = pytest.mark.integration

VEHICLE = re.compile("V[A-Z][0-9]{3}")


def _column(document: Dict[str, Any], expose: str, name: str) -> Dict[str, Any]:
    held = next(e for e in document["exposes"] if e["exposeId"] == expose)
    found: Dict[str, Any] = next(c for c in held["contract"]["schema"] if c["name"] == name)
    return found


def _formatted_vehicles(document: Dict[str, Any]) -> None:
    for expose in document["exposes"]:
        for column in expose["contract"]["schema"]:
            if column["name"] == "vehicle_id":
                column["type"] = "STRING"
    natural = _column(document, HISTORY, "vehicle_id")
    natural["identifierFormat"] = [{"prefixes": ["V"], "mask": "A999"}]


def _list_vehicles(document: Dict[str, Any]) -> None:
    space = document["extensions"][NAMESPACE]
    for emit, dated in ((HISTORY, "valid_from"), (EVENTS, "changed_at")):
        fidelity = space["emits"][emit]["fidelity"]
        fidelity["properties"][0]["column"] = dated
    for emit in space["emits"].values():
        emit["fidelity"]["columns"].pop("vehicle_id", None)
    space["identifiers"] = {HISTORY: {"vehicle_id": {}}}


def _formatted_events(document: Dict[str, Any]) -> None:
    _column(document, EVENTS, "event_id").update(
        {"type": "STRING", "identifierFormat": [{"prefixes": ["E"], "mask": "9999999"}]}
    )


def _list_events(document: Dict[str, Any]) -> None:
    document["extensions"][NAMESPACE]["identifiers"] = {EVENTS: {"event_id": {}}}


def test_a_history_with_a_formatted_natural_key_goes_on_with_its_entities_keys(
    tmp_path: Path,
) -> None:
    held = build(tmp_path, contract=_formatted_vehicles, simulation=_list_vehicles)
    layout = RunLayout.for_state_dir(held.state, held.run_id)
    header = json.loads(layout.seam_attestation_path(HISTORY).read_text("utf-8"))["columns"]
    at = header.index("vehicle_id")
    genesis = {
        json.loads(line)[at] for line in layout.emit_path(HISTORY).read_text("utf-8").splitlines()
    }
    assert genesis and all(VEHICLE.fullmatch(value) for value in genesis)
    start_clone(
        held.bundle,
        run_id=held.run_id,
        state_dir=held.state,
        clone_dir=tmp_path / "clone",
        ticks=60,
    )
    events = json.loads(layout.seam_attestation_path(EVENTS).read_text("utf-8"))["columns"]
    streamed = {
        json.loads(line)[events.index("vehicle_id")]
        for part in sorted((tmp_path / "clone" / "segments" / "streams" / EVENTS).iterdir())
        for line in part.read_text("utf-8").splitlines()
    }
    assert streamed and streamed <= genesis


def test_a_stream_whose_own_key_follows_a_format_is_refused_by_name(tmp_path: Path) -> None:
    bundle = prepare(tmp_path, contract=_formatted_events, simulation=_list_events)
    refused = plan(bundle, state_dir=tmp_path / "state")
    assert not refused.success
    assert "FLX-3403" in refused.stderr
    assert EVENTS in refused.stderr and "event_id" in refused.stderr
    assert "a key that follows an identifier format is not" in " ".join(refused.stderr.split())
