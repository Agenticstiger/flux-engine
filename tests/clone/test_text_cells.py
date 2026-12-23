# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A living clone over text cells written by a pinned Faker (ADR 0030, KERNEL-SPEC-2 section 6.5).

A text cell reads its row's own stream and nothing counted over the rows, so a clone needs no rule of
its own: a history's text is an entity's, repeated on each of its versions, and a continued event has
the text of its own row number.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
from faker.factory import Factory

from flux_engine.clone import Arrival, verify_clone
from flux_engine.clone.run import start_clone
from flux_engine.stages.layout import RunLayout
from tests.clone.test_run import _world_of
from tests.kernel2.text_reference import ReferenceRandom
from tests.stages._fleet import HISTORY, NAMESPACE

from ._recorded import EVENTS, build, chained, gains

pytestmark = pytest.mark.integration


def _text_columns(document: Dict[str, Any]) -> None:
    for expose, name in ((HISTORY, "driver"), (EVENTS, "driver"), (EVENTS, "remark")):
        held = next(e for e in document["exposes"] if e["exposeId"] == expose)
        held["contract"]["schema"].append({"name": name, "type": "STRING", "required": True})


def _list_text(document: Dict[str, Any]) -> None:
    space = document["extensions"][NAMESPACE]
    one = {"en_GB": "1"}
    space["text"] = {
        "faker": "40.54.0",
        "columns": {
            HISTORY: {"driver": {"formatter": "name", "locales": one}},
            EVENTS: {"remark": {"formatter": "sentence", "locales": one}},
        },
    }
    space["emits"][EVENTS]["fidelity"]["columns"]["driver"] = {"levels": {"unread": "1"}}


def _rows(header: List[str], text: str) -> List[Dict[str, Any]]:
    return [dict(zip(header, json.loads(line), strict=True)) for line in text.splitlines() if line]


def test_a_continued_event_holds_its_entitys_text_and_one_of_its_own(tmp_path: Path) -> None:
    held = build(tmp_path, contract=_text_columns, simulation=_list_text)
    layout = RunLayout.for_state_dir(held.state, held.run_id)

    def header(emit: str) -> List[str]:
        found: List[str] = json.loads(layout.seam_attestation_path(emit).read_text("utf-8"))[
            "columns"
        ]
        return found

    drivers: Dict[Any, str] = {}
    for row in _rows(header(HISTORY), layout.emit_path(HISTORY).read_text("utf-8")):
        assert drivers.setdefault(row["vehicle_id"], row["driver"]) == row["driver"]
    genesis = _rows(header(EVENTS), layout.emit_path(EVENTS).read_text("utf-8"))
    start_clone(
        held.bundle,
        run_id=held.run_id,
        state_dir=held.state,
        clone_dir=tmp_path / "clone",
        ticks=60,
    )
    streamed = [
        row
        for part in sorted((tmp_path / "clone" / "segments" / "streams" / EVENTS).iterdir())
        for row in _rows(header(EVENTS), part.read_text("utf-8"))
    ]
    assert streamed
    assert all(row["driver"] == drivers[row["vehicle_id"]] for row in genesis + streamed)
    remarks = [row["remark"] for row in genesis + streamed]
    assert all(remarks) and len(set(remarks)) > 0.95 * len(remarks)


def test_a_new_entity_takes_the_text_of_its_own_row_and_keeps_it(tmp_path: Path) -> None:
    """Candidate ``m``'s name is the reference's at row ``N + m`` of the history's emit."""
    grown = gains()
    held = build(
        tmp_path,
        **{
            **grown,
            "contract": chained(grown["contract"], _text_columns),
            "simulation": chained(grown["simulation"], _list_text),
        },
    )
    stream = _world_of(held).streams[0]
    cont, rows_of = stream.cont, stream.arrival_rows
    assert rows_of is not None
    faker = Factory.create("en_GB")
    names = [item.column.name for item in stream.history_plan.columns]
    genesis = stream.history_plan.rows
    for candidate in range(12):
        path = ("sim", cont.sim_id, "gen", HISTORY, "row", genesis + candidate, "rule")
        faker.random = ReferenceRandom(cont.root.digest, (*path, '["text","driver"]'))
        row = rows_of.row(Arrival(candidate, cont.horizon + 1))
        assert dict(zip(names, row, strict=True))["driver"] == faker.name()
    where = tmp_path / "clone"
    start_clone(held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=where, ticks=60)
    layout = RunLayout.for_state_dir(held.state, held.run_id)
    header = json.loads(layout.seam_attestation_path(EVENTS).read_text("utf-8"))["columns"]
    drivers: Dict[Any, set[str]] = {}
    for part in sorted((where / "segments" / "streams" / EVENTS).iterdir()):
        for event in _rows(header, part.read_text("utf-8")):
            drivers.setdefault(event["vehicle_id"], set()).add(event["driver"])
    arrived = {vehicle: names for vehicle, names in drivers.items() if vehicle > 60}
    assert arrived and all(len(names) == 1 for names in drivers.values())
    assert verify_clone(where).ok and verify_clone(where, from_checkpoint=True).ok
