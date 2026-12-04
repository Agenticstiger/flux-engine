# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The privacy badge: one function over a clone's recorded evidence, and no surface computes it."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from flux_engine.clone import start_clone
from flux_engine.clone.badge import badge_for
from flux_engine.clone.directory import CloneDirectory
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.plan import PROFILE_PIN_KEY
from tests.clone._recorded import Recorded, build

pytestmark = pytest.mark.integration

DIGEST = "sha256:" + "d" * 64


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


def _clone(held: Recorded, where: Path, state: Path) -> Path:
    clone = where / "clone"
    start_clone(held.bundle, run_id=held.run_id, state_dir=state, clone_dir=clone, ticks=1)
    return clone


def _with_plan(held: Recorded, where: Path, **members: object) -> Path:
    """A clone whose cited run's plan carries *members* besides what it had."""
    state = where / "state"
    shutil.copytree(held.state, state)
    clone = _clone(held, where, state)
    layout = RunLayout.for_state_dir(state, held.run_id)
    plan = json.loads(layout.plan_path.read_text("utf-8"))
    plan.update(members)
    layout.plan_path.write_text(json.dumps(plan), "utf-8")
    return clone


def test_a_bundle_that_pins_no_profile_reads_declared_numbers_only(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = _clone(recorded, tmp_path, recorded.state)
    with CloneDirectory.open(clone) as directory:
        badge = badge_for(directory)
    assert badge.text == "declared numbers only"
    assert badge.receipt_digest is None and "no profile" in badge.reason


def test_a_pinned_profile_with_no_privacy_receipt_reads_unverified(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = _with_plan(recorded, tmp_path, **{PROFILE_PIN_KEY: DIGEST})
    with CloneDirectory.open(clone) as directory:
        badge = badge_for(directory)
    assert badge.text == "unverified: no privacy receipt"
    assert badge.receipt_digest is None


def test_a_privacy_receipt_member_in_the_plan_is_not_read(
    recorded: Recorded, tmp_path: Path
) -> None:
    digest = "sha256:" + "e" * 64
    clone = _with_plan(recorded, tmp_path, **{PROFILE_PIN_KEY: DIGEST, "privacyReceipt": digest})
    with CloneDirectory.open(clone) as directory:
        badge = badge_for(directory)
    assert badge.text == "unverified: no privacy receipt"
    assert badge.receipt_digest is None


def test_evidence_that_cannot_be_read_is_never_a_better_badge(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = _with_plan(recorded, tmp_path)
    shutil.rmtree(tmp_path / "state")
    with CloneDirectory.open(clone) as directory:
        badge = badge_for(directory)
    assert badge.text == "unverified: not checked" and "cannot be read" in badge.reason


def test_a_plan_above_its_cap_reads_not_checked_with_its_reason(
    recorded: Recorded, tmp_path: Path
) -> None:
    from flux_engine.clone.badge import PLAN_LIMIT

    clone = _with_plan(recorded, tmp_path)
    layout = RunLayout.for_state_dir(tmp_path / "state", recorded.run_id)
    os.truncate(layout.plan_path, PLAN_LIMIT + 1)
    badge = badge_for(clone)
    assert badge.text == "unverified: not checked"
    assert "above 16 MiB" in badge.reason


def test_a_plan_that_is_a_link_is_not_followed(recorded: Recorded, tmp_path: Path) -> None:
    clone = _with_plan(recorded, tmp_path, **{PROFILE_PIN_KEY: DIGEST})
    layout = RunLayout.for_state_dir(tmp_path / "state", recorded.run_id)
    held = layout.plan_path.read_bytes()
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_bytes(held)
    layout.plan_path.unlink()
    layout.plan_path.symlink_to(elsewhere)
    badge = badge_for(clone)
    assert badge.text == "unverified: not checked" and "cannot be read" in badge.reason


def test_the_badge_of_a_path_is_the_badge_of_the_open_directory(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = _with_plan(recorded, tmp_path, **{PROFILE_PIN_KEY: DIGEST})
    with CloneDirectory.open(clone) as directory:
        assert badge_for(clone) == badge_for(directory)
