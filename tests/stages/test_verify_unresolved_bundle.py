# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``verify`` fails when it cannot read what the run's own bundle declares.

The bundle is the run's, its ``inputDigest`` is the recorded one, and the engine refuses an entry of
it: a run recorded by another version of the engine that took the entry. The rules, the
relationships, the contract's ranges and the exposure lines are read from the bundle, so none of
them is checked, and a verify that checked nothing of them must not pass. Every other leg still
runs and is reported. Each run here is planned and applied as any other; only what reads it
afterwards refuses.
"""

from __future__ import annotations

import json
from importlib import import_module
from pathlib import Path
from typing import Any, List, Tuple

import pytest

from flux_engine.core import clock
from flux_engine.core.errors import FluxError
from flux_engine.generator import declared_range
from flux_engine.generator.relations import FLX_3403
from flux_engine.seam import resolve
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.run import run
from flux_engine.stages.ship import ship
from flux_engine.stages.verify import verify

from . import _fleet as fleet
from .test_event_projection_run import _shipped
from .test_exposure_run import Pinned

pytestmark = pytest.mark.integration

verify_module = import_module("flux_engine.stages.verify")

REASON = "recording the first baseline of this run"
WAY_OUT = "or correct the bundle and plan again"


def _refuse(*_: Any, **__: Any) -> Any:
    raise FluxError(FLX_3403, "this version does not take the entry")


@pytest.fixture()
def recorded(tmp_path: Path) -> Tuple[Path, RunLayout]:
    bundle = fleet.bundle(tmp_path)
    return bundle, fleet.run_bundle(bundle, tmp_path / "state")


def _verified(recorded: Tuple[Path, RunLayout], **options: Any) -> Any:
    bundle, layout = recorded
    return verify(bundle, run_id=layout.run_id, state_dir=layout.state_dir, **options)


def _baselines(layout: RunLayout) -> List[Path]:
    return sorted((layout.state_dir / "golden").glob("**/*.json"))


def test_a_run_whose_own_bundle_is_refused_fails_with_the_refusals_code(
    recorded: Tuple[Path, RunLayout], monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _verified(recorded)
    assert before.success, before.stderr
    monkeypatch.setattr(resolve, "check_events", _refuse)
    after = _verified(recorded)
    assert (after.exit_code, after.error_code) == (1, "FLX-3403")
    assert "this version does not take the entry" in after.stderr
    unread = "its rules, its relationships and its contract's ranges were not checked"
    assert unread in after.stderr
    assert WAY_OUT in after.stderr
    # Every leg that does not read the bundle's declarations still says what it found.
    assert "  checks: not run -- the bundle cannot be read (FLX-3403)" in after.stdout
    from_the_bundle = ("  rules ", "  integrity ")
    kept = [line for line in before.stdout.splitlines() if not line.startswith(from_the_bundle)]
    assert "  rfc-04 vectors: 0 failure(s)" in kept and len(kept) < len(before.stdout.splitlines())
    assert [line for line in after.stdout.splitlines() if line in kept] == kept
    assert after.artifacts["artifactComponents"]["ok"] is True
    assert after.artifacts["rules"]["ok"] is False
    assert after.artifacts["rules"]["notChecked"] == ["the bundle cannot be read (FLX-3403)"]


def test_the_message_names_the_version_that_recorded_the_run(
    recorded: Tuple[Path, RunLayout], monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine import __version__

    monkeypatch.setattr(resolve, "check_events", _refuse)
    assert f"the engine version that recorded the run ({__version__})" in _verified(recorded).stderr


def test_no_golden_baseline_is_recorded_for_such_a_run(
    recorded: Tuple[Path, RunLayout], monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patched:
        patched.setattr(resolve, "check_events", _refuse)
        refused = _verified(recorded, update_golden=True, reason=REASON)
    assert (refused.exit_code, refused.error_code) == (1, "FLX-3403")
    assert "refusing to update the golden baseline" in refused.stderr
    assert "this version does not take the entry" in refused.stderr
    assert _baselines(recorded[1]) == []
    assert _verified(recorded, update_golden=True, reason=REASON).success
    assert len(_baselines(recorded[1])) == 1


def test_ship_gives_the_same_code_and_packs_nothing(
    recorded: Tuple[Path, RunLayout], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle, layout = recorded
    monkeypatch.setattr(resolve, "check_events", _refuse)
    shipped = _shipped(bundle, layout, tmp_path)
    assert (shipped.exit_code, shipped.error_code) == (1, _verified(recorded).error_code)
    assert not list(tmp_path.glob("out/*"))


def test_ship_names_the_refusal_before_an_emit_it_would_withhold(
    recorded: Tuple[Path, RunLayout], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No slice is given, so every emit would be withheld: nothing was checked, and that comes first."""
    bundle, layout = recorded
    out = {"out_dir": tmp_path / "out", "state_dir": layout.state_dir}
    assert ship(bundle, run_id=layout.run_id, **out).error_code == "FLX-8001"
    monkeypatch.setattr(resolve, "check_events", _refuse)
    assert ship(bundle, run_id=layout.run_id, **out).error_code == "FLX-3403"


def test_moved_artifacts_keep_their_code(
    recorded: Tuple[Path, RunLayout], monkeypatch: pytest.MonkeyPatch
) -> None:
    victim = recorded[1].emit_path(fleet.VISIT)
    victim.write_bytes(victim.read_bytes() + b"\n")
    monkeypatch.setattr(resolve, "check_events", _refuse)
    after = _verified(recorded)
    assert (after.exit_code, after.error_code) == (1, "FLX-2110")


def test_ranges_that_cannot_be_read_fail_the_run_and_are_said(
    recorded: Tuple[Path, RunLayout], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(declared_range, "declared_ranges_of", _refuse)
    after = _verified(recorded)
    assert (after.exit_code, after.error_code) == (1, "FLX-3403")
    assert "its contract's ranges were not checked" in after.stderr
    assert "its rules" not in after.stderr
    line = "not checked: the bundle cannot be read (FLX-3403)"
    assert f"  ranges: {line}" in after.stdout.splitlines()
    assert after.artifacts["rangesNotChecked"] == [line]
    assert after.artifacts["rules"]["ok"] is True


def test_an_exposure_line_that_cannot_be_read_fails_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pinned = Pinned(tmp_path)
    assert pinned.verify().success
    monkeypatch.setattr(clock, "declared_time_bounds", _refuse)
    after = pinned.verify()
    assert (after.exit_code, after.error_code) == (1, "FLX-3403")
    assert "its exposure lines were not checked" in after.stderr
    assert "exposure" not in after.artifacts


def test_run_with_verify_stops_with_the_same_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(declared_range, "declared_ranges_of", _refuse)
    stopped = run(fleet.bundle(tmp_path), state_dir=tmp_path / "state", verify=True)
    assert (stopped.exit_code, stopped.error_code) == (1, "FLX-3403")
    assert "its contract's ranges were not checked" in stopped.stderr


def test_a_golden_regression_keeps_its_code_and_the_refusal_is_said(
    recorded: Tuple[Path, RunLayout], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _verified(recorded, update_golden=True, reason=REASON).success
    (baseline,) = _baselines(recorded[1])
    held = json.loads(baseline.read_text("utf-8"))
    baseline.write_text(json.dumps({**held, "baselineDigest": "sha256:" + "0" * 64}), "utf-8")
    monkeypatch.setattr(resolve, "check_events", _refuse)
    after = _verified(recorded)
    assert (after.exit_code, after.error_code) == (1, "FLX-2114")
    assert "this version does not take the entry" in after.stderr


def test_seasonal_rates_that_cannot_be_read_fail_the_run_and_every_part_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rates are read with the emits, so nothing of the bundle is read when they are refused."""
    pinned = Pinned(tmp_path)
    monkeypatch.setattr(resolve, "declared_rates", _refuse)
    after = pinned.verify()
    assert (after.exit_code, after.error_code) == (1, "FLX-3403")
    assert (
        "its rules, its relationships, its contract's ranges, its seasonal rates and its exposure "
        "lines were not checked" in after.stderr
    )


@pytest.mark.parametrize("version", [None, 20, ["0.19.0"]])
def test_a_run_that_does_not_say_its_version_is_told_the_way_out_without_one(version: Any) -> None:
    unread = [verify_module._Unread("its rules", FluxError(FLX_3403, "refused"))]
    said = verify_module._unread_detail(unread, {"engineVersion": version})
    assert (
        "its rules were not checked; verify with the engine version that recorded the run, " in said
    )
    assert said.endswith(WAY_OUT)


def test_a_bundle_with_consumers_is_refused_before_the_legs_with_the_same_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The queries read every emit first, so such a run was refused before this rule and still is."""
    from .test_verify_queries import Built  # skips this test alone without the query packages

    built = Built(tmp_path)
    monkeypatch.setattr(resolve, "resolve_all_emits", _refuse)
    after = built.verify()
    assert (after.exit_code, after.error_code) == (1, "FLX-3403")
