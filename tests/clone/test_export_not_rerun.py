# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``replay`` and ``apply`` refuse a clone export, and leave every file of it as it was.

An export is a static record of a clone as of a tick, not a run the engine can generate again from
its plan: applying it over its own directory would write the recorded run's rows over the clone's.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict

import pytest

from flux_engine.clone import start_clone
from flux_engine.clone.export import ExportReport, export_clone
from flux_engine.core.errors import FluxError
from flux_engine.stages.apply import apply
from flux_engine.stages.replay import replay
from tests.clone._recorded import Recorded, build, tracked_model

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"), **tracked_model())


@pytest.fixture(scope="module")
def exported(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> ExportReport:
    where = tmp_path_factory.mktemp("clones") / "clone"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=9,
    )
    return export_clone(where, to=tmp_path_factory.mktemp("export"), state_dir=recorded.state)


def _bytes_of(root: Path) -> Dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_apply_of_an_export_is_refused_and_writes_nothing(
    recorded: Recorded, exported: ExportReport
) -> None:
    run_dir = Path(exported.run_dir)
    state = run_dir.parent.parent
    before = _bytes_of(state)
    result = apply(recorded.bundle, run_id=exported.run_id, state_dir=state, auto_plan=False)
    assert result.exit_code == 1
    assert result.error_code == "FLX-2102"
    assert "clone export" in result.stderr and "fluxsim verify" in result.stderr
    assert _bytes_of(state) == before


def test_replay_of_an_export_is_refused_and_writes_nothing(
    recorded: Recorded, exported: ExportReport
) -> None:
    run_dir = Path(exported.run_dir)
    state = run_dir.parent.parent
    before = _bytes_of(state)
    result = replay(
        recorded.bundle,
        run_id=exported.run_id,
        assert_digest=exported.run_digest,
        state_dir=state,
    )
    assert result.exit_code == 1
    assert result.error_code == "FLX-2102"
    assert "clone export" in result.stderr
    assert _bytes_of(state) == before


def test_a_clone_is_not_started_from_an_export(
    recorded: Recorded, exported: ExportReport, tmp_path: Path
) -> None:
    run_dir = Path(exported.run_dir)
    state = run_dir.parent.parent
    before = _bytes_of(state)
    with pytest.raises(FluxError) as caught:
        start_clone(
            recorded.bundle,
            run_id=exported.run_id,
            state_dir=state,
            clone_dir=tmp_path / "again",
            ticks=1,
        )
    message = str(caught.value)
    assert caught.value.code.code == "FLX-3407"
    assert "clone export" in message and "clone replay" in message
    assert "overwrite" not in message
    assert str(tmp_path) not in message and "/" not in message.split(" -- ", 1)[1]
    assert message.count("FLX-") == 1
    assert _bytes_of(state) == before
    assert not (tmp_path / "again").exists() or not any((tmp_path / "again").iterdir())
