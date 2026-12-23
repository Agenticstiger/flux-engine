# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A clone of a run that was recorded with an ``events`` entry a new plan is refused (ADR 0027).

The entry maps the event's own key column under ``after``. No entity of the run ends, so no event lost
its key and the run verified in 0.19.0. A clone makes that first run again for each of its commands,
so every one of them reads the entry as it was made.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.clone import (
    clone_status,
    export_clone,
    fork_clone,
    resume_clone,
    start_clone,
    step_clone,
    verify_clone,
)
from flux_engine.core.errors import FluxError
from flux_engine.seam import projections
from flux_engine.stages.pipeline import declared_rows_at
from tests.clone._recorded import EVENTS, Recorded, build
from tests.stages._fleet import NAMESPACE

pytestmark = pytest.mark.integration


def _nullable_key(contract: Dict[str, Any]) -> None:
    (events,) = [item for item in contract["exposes"] if item["exposeId"] == EVENTS]
    (key,) = [c for c in events["contract"]["schema"] if c["name"] == "vehicle_id"]
    key["required"] = False


def _mapped_key(simulation: Dict[str, Any]) -> None:
    entry = simulation["extensions"][NAMESPACE]["events"][0]
    entry.setdefault("after", {})["vehicle_id"] = "vehicle_id"


@pytest.fixture()
def recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Recorded:
    """The run as 0.19.0 recorded it: only its plan is made without the refusal."""
    with monkeypatch.context() as patched:
        patched.setattr(projections, "_entity_pairs", lambda *_: ())  # the plan sees no key column
        return build(tmp_path, contract=_nullable_key, simulation=_mapped_key)


def test_a_new_plan_of_the_bundle_is_refused(tmp_path: Path) -> None:
    with pytest.raises((FluxError, AssertionError), match="holds the natural entity"):
        build(tmp_path, contract=_nullable_key, simulation=_mapped_key)


def test_the_size_of_a_new_start_is_refused_as_its_plan_is(recorded: Recorded) -> None:
    """What a start would make is asked before it, so it must not promise a run the plan refuses."""
    with pytest.raises(FluxError, match="holds the natural entity") as caught:
        declared_rows_at(recorded.bundle)
    assert caught.value.code.code == "FLX-3403"


def test_every_clone_command_goes_on_with_a_run_recorded_with_the_entry(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "clone"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=6,
    )
    assert verify_clone(where).ok
    step_clone(where, ticks=2)
    resume_clone(where, ticks=2)
    fork_clone(where, clone_dir_new=tmp_path / "fork", at=8)
    assert resume_clone(tmp_path / "fork", ticks=2).head == clone_status(where).head
    exported = export_clone(where, to=tmp_path / "export", state_dir=recorded.state)
    assert exported.through == 10
