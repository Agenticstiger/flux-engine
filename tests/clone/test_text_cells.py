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

from flux_engine.clone.run import start_clone
from flux_engine.stages.layout import RunLayout
from tests.stages._fleet import HISTORY, NAMESPACE

from ._recorded import EVENTS, build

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
    return [
        dict(zip(header, json.loads(line), strict=True)) for line in text.splitlines() if line
    ]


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
