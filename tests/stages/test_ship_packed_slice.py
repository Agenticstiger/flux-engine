# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim ship`` never packs the committed slice: the owner's real records stay out of the pack.

The evidence pack is made to be shared, and the committed slice is the owner's records. A slice kept
inside the bundle, or a copy of it there under another name, would travel with the pack, so ship
refuses (``FLX-8003``) before it commits or packs anything.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Tuple

import pytest

from flux_engine.stages.apply import apply
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.ship import ship

from .conftest import FIXTURE_BUNDLE

pytestmark = pytest.mark.integration

EXPOSE_ID = "payment_recovery_moment"


def _applied(tmp_path: Path, state: Path) -> Tuple[Path, RunLayout]:
    bundle = tmp_path / "bundle"
    shutil.copytree(FIXTURE_BUNDLE, bundle)
    result = apply(bundle, state_dir=state)
    assert result.success, result.stderr
    return bundle, RunLayout.for_state_dir(state, str(result.artifacts["run_id"]))


def _rows(applied: RunLayout) -> str:
    attestation = json.loads(applied.seam_attestation_path(EXPOSE_ID).read_text(encoding="utf-8"))
    rows = [
        dict(zip(attestation["columns"], json.loads(line), strict=True))
        for line in applied.emit_path(EXPOSE_ID).read_text(encoding="utf-8").splitlines()
        if line
    ]
    return "\n".join(json.dumps(row) for row in rows) + "\n"


def _ship(bundle: Path, applied: RunLayout, out_dir: Path, slice_path: Path) -> Any:
    return ship(
        bundle,
        run_id=applied.run_id,
        out_dir=out_dir,
        state_dir=applied.state_dir,
        committed_slice={EXPOSE_ID: f"file://{slice_path}"},
    )


def test_a_slice_kept_inside_the_bundle_is_refused(tmp_path: Path) -> None:
    bundle, applied = _applied(tmp_path, tmp_path / ".flux")
    inside = bundle / "slice.ndjson"
    inside.write_text(_rows(applied), encoding="utf-8")
    refused = _ship(bundle, applied, tmp_path / "out", inside)
    assert refused.error_code == "FLX-8003", refused.stderr
    assert "which ship packs" in refused.stderr
    assert not (applied.state_dir / "boundary").exists()
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())


def test_a_copy_of_the_slice_in_the_bundle_is_refused(tmp_path: Path) -> None:
    bundle, applied = _applied(tmp_path, tmp_path / ".flux")
    rows = _rows(applied)
    outside = tmp_path / "slice.ndjson"
    outside.write_text(rows, encoding="utf-8")
    (bundle / "notes").mkdir()
    (bundle / "notes" / "rows.ndjson").write_text(rows, encoding="utf-8")
    refused = _ship(bundle, applied, tmp_path / "out", outside)
    assert refused.error_code == "FLX-8003", refused.stderr
    assert "has the bytes of the committed slice" in refused.stderr


def test_a_slice_kept_apart_is_not_refused_by_this_check(tmp_path: Path) -> None:
    bundle, applied = _applied(tmp_path, tmp_path / ".flux")
    outside = tmp_path / "slice.ndjson"
    outside.write_text(_rows(applied), encoding="utf-8")
    shipped = _ship(bundle, applied, tmp_path / "out", outside)
    assert shipped.error_code != "FLX-8003", shipped.stderr


def test_a_slice_inside_a_bundle_that_is_also_the_state_directory_is_refused(
    tmp_path: Path,
) -> None:
    bundle = tmp_path / "bundle"
    shutil.copytree(FIXTURE_BUNDLE, bundle)
    result = apply(bundle, state_dir=bundle)
    assert result.success, result.stderr
    applied = RunLayout.for_state_dir(bundle, str(result.artifacts["run_id"]))
    (bundle / "data").mkdir()
    inside = bundle / "data" / "slice.ndjson"
    inside.write_text(_rows(applied), encoding="utf-8")
    refused = _ship(bundle, applied, tmp_path / "out", inside)
    assert refused.error_code == "FLX-8003", refused.stderr
