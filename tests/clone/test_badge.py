# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The privacy badge: one function over a clone's recorded evidence, and no surface computes it.

A clone is started from a recorded run once, and a test that needs the run to pin a profile or to
record a receipt rewrites the run's files and the clone's manifest together (``_rebound``), so every
link of the chain still holds until the test breaks one. ``badge_for`` of a path reads only
``source.json`` and ``clone.json`` of the clone, so those clones are read by path.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from flux_engine.clone import start_clone
from flux_engine.clone.badge import PLAN_LIMIT, RECEIPT_ONLY, badge_for, badge_of_receipt
from flux_engine.clone.directory import CloneDirectory
from flux_engine.clone.receipt_check import (
    FAIL,
    NOT_APPLICABLE,
    NOT_CHECKED,
    NOT_RECORDED,
    PASS,
    ReceiptLine,
)
from flux_engine.core.digest import build_plan_digest, digest_of_document
from flux_engine.governance.ledger_receipt import receipt_digest
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.plan import PROFILE_PIN_KEY
from tests.clone._recorded import Recorded, build

pytestmark = pytest.mark.integration

DIGEST = "sha256:" + "d" * 64
RECEIPT: Dict[str, Any] = {"receiptFormat": "1-0-0", "budget": {}, "mechanisms": [], "ledgers": []}


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


def _clone(held: Recorded, where: Path, state: Path) -> Path:
    clone = where / "clone"
    start_clone(held.bundle, run_id=held.run_id, state_dir=state, clone_dir=clone, ticks=1)
    return clone


def _write(path: Path, document: Any) -> None:
    path.write_text(json.dumps(document), "utf-8")


def _rebound(
    held: Recorded,
    where: Path,
    *,
    pin: bool = False,
    receipt: Optional[Dict[str, Any]] = None,
) -> Path:
    """A clone of a run that pins a profile and records *receipt*, with every digest consistent.

    The clone is started from the genuine run. Its run's plan and run digest file are then
    rewritten, each naming the other, and the clone's manifest names the new run digest, so the
    chain holds from the genesis to the receipt.
    """
    state = where / "state"
    shutil.copytree(held.state, state)
    clone = _clone(held, where, state)
    layout = RunLayout.for_state_dir(state, held.run_id)
    plan = json.loads(layout.plan_path.read_text("utf-8"))
    run_digest = json.loads(layout.run_digest_path.read_text("utf-8"))
    if pin:
        plan[PROFILE_PIN_KEY] = DIGEST
    if receipt is not None:
        plan["privacyReceipt"] = run_digest["privacyReceipt"] = receipt_digest(receipt)
        _write(layout.privacy_receipt_path, receipt)
    plan["planDigest"] = run_digest["planDigest"] = build_plan_digest(plan).ref.value
    _write(layout.plan_path, plan)
    _write(layout.run_digest_path, run_digest)
    manifest = json.loads((clone / "clone.json").read_text("utf-8"))
    manifest["genesis"] = digest_of_document(run_digest, subject="runDigest").value
    _write(clone / "clone.json", manifest)
    return clone


def test_a_bundle_that_pins_no_profile_reads_declared_numbers_only(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = _clone(recorded, tmp_path, recorded.state)
    with CloneDirectory.open(clone) as directory:
        badge = badge_for(directory)
    assert badge.text == "declared numbers only"
    assert badge.receipt_digest is None and "no profile" in badge.reason


def test_the_badge_of_a_path_is_the_badge_of_the_open_directory(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = _clone(recorded, tmp_path, recorded.state)
    with CloneDirectory.open(clone) as directory:
        assert badge_for(clone) == badge_for(directory)


def test_a_pinned_profile_with_no_privacy_receipt_reads_unverified(
    recorded: Recorded, tmp_path: Path
) -> None:
    badge = badge_for(_rebound(recorded, tmp_path, pin=True))
    assert badge.text == "unverified: no privacy receipt"
    assert badge.receipt_digest is None


def test_a_receipt_whose_chain_holds_reads_what_was_checked_and_never_verified(
    recorded: Recorded, tmp_path: Path
) -> None:
    badge = badge_for(_rebound(recorded, tmp_path, pin=True, receipt=RECEIPT))
    assert badge.text == RECEIPT_ONLY == "receipt verified; full checks not run on this head"
    assert badge.text != "verified"
    assert badge.receipt_digest == receipt_digest(RECEIPT)
    assert "clone verify" in badge.reason


def test_a_receipt_edited_after_the_plan_named_it_reads_unverified_with_no_digest(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = _rebound(recorded, tmp_path, pin=True, receipt=RECEIPT)
    layout = RunLayout.for_state_dir(tmp_path / "state", recorded.run_id)
    _write(layout.privacy_receipt_path, {**RECEIPT, "mechanisms": ["laplace"]})
    badge = badge_for(clone)
    assert badge.text == "unverified: the run's evidence does not hold"
    assert "does not hash" in badge.reason and badge.receipt_digest is None


def test_a_plan_edited_to_name_a_receipt_is_not_read_as_one(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = _clone(recorded, tmp_path, recorded.state)
    shutil.copytree(recorded.state, tmp_path / "state")
    source = json.loads((clone / "source.json").read_text("utf-8"))
    source["stateDir"] = str(tmp_path / "state")
    _write(clone / "source.json", source)
    layout = RunLayout.for_state_dir(tmp_path / "state", recorded.run_id)
    plan = json.loads(layout.plan_path.read_text("utf-8"))
    plan.update({PROFILE_PIN_KEY: DIGEST, "privacyReceipt": "sha256:" + "e" * 64})
    _write(layout.plan_path, plan)
    badge = badge_for(clone)
    assert badge.text == "unverified: the run's evidence does not hold"
    assert badge.receipt_digest is None


def test_a_run_digest_file_that_is_not_the_genesis_reads_unverified(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = _rebound(recorded, tmp_path, pin=True, receipt=RECEIPT)
    manifest = json.loads((clone / "clone.json").read_text("utf-8"))
    manifest["genesis"] = "sha256:" + "0" * 64
    _write(clone / "clone.json", manifest)
    badge = badge_for(clone)
    assert badge.text == "unverified: the run's evidence does not hold"
    assert "genesis" in badge.reason


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (lambda where, clone, layout: shutil.rmtree(where / "state"), "cannot be read"),
        (lambda where, clone, layout: layout.privacy_receipt_path.unlink(), "receipt is not there"),
        (lambda where, clone, layout: (clone / "clone.json").write_text("{", "utf-8"), "manifest"),
    ],
    ids=["no state directory", "no receipt", "no manifest"],
)
def test_evidence_that_cannot_be_read_is_never_a_better_badge(
    recorded: Recorded, tmp_path: Path, damage: Any, reason: str
) -> None:
    clone = _rebound(recorded, tmp_path, pin=True, receipt=RECEIPT)
    damage(tmp_path, clone, RunLayout.for_state_dir(tmp_path / "state", recorded.run_id))
    badge = badge_for(clone)
    assert badge.text == "unverified: not checked" and reason in badge.reason
    assert "cannot be read" in badge.reason and badge.receipt_digest is None


@pytest.mark.parametrize("state_dir", ["a\u0000b", "\ud800x"], ids=["a NUL", "a lone surrogate"])
def test_a_state_directory_that_is_no_path_reads_not_checked_and_never_raises(
    recorded: Recorded, tmp_path: Path, state_dir: str
) -> None:
    clone = _clone(recorded, tmp_path, recorded.state)
    source = json.loads((clone / "source.json").read_text("utf-8"))
    source["stateDir"] = state_dir
    (clone / "source.json").write_text(json.dumps(source), "utf-8")
    badge = badge_for(clone)
    assert badge.text == "unverified: not checked" and "cannot be read" in badge.reason


def test_a_source_nested_past_the_parser_reads_not_checked_and_never_raises(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = _clone(recorded, tmp_path, recorded.state)
    depth = 200_000
    (clone / "source.json").write_text('{"a":' + "[" * depth + "]" * depth + "}", "utf-8")
    assert badge_for(clone).text == "unverified: not checked"


def test_a_plan_that_names_a_list_for_its_receipt_does_not_hold(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = _rebound(recorded, tmp_path, pin=True)
    layout = RunLayout.for_state_dir(tmp_path / "state", recorded.run_id)
    plan = json.loads(layout.plan_path.read_text("utf-8"))
    plan["privacyReceipt"] = [{}]
    plan["planDigest"] = build_plan_digest(plan).ref.value
    _write(layout.plan_path, plan)
    badge = badge_for(clone)
    assert badge.text.startswith("unverified") and badge.receipt_digest is None


@pytest.mark.parametrize(
    ("damage", "text", "reason"),
    [
        (
            lambda layout: os.truncate(layout.plan_path, PLAN_LIMIT + 1),
            "unverified: not checked",
            "above 16 MiB",
        ),
        (
            lambda layout: _write(layout.privacy_receipt_path, RECEIPT),
            "unverified: the run's evidence does not hold",
            "beside a plan that names none",
        ),
    ],
    ids=["a plan above its cap", "a receipt beside a plan that names none"],
)
def test_a_run_whose_files_break_a_rule_reads_the_rule_it_broke(
    recorded: Recorded, tmp_path: Path, damage: Any, text: str, reason: str
) -> None:
    clone = _rebound(recorded, tmp_path, pin=True)
    damage(RunLayout.for_state_dir(tmp_path / "state", recorded.run_id))
    badge = badge_for(clone)
    assert badge.text == text and reason in badge.reason


def test_a_plan_that_is_a_link_is_not_followed(recorded: Recorded, tmp_path: Path) -> None:
    clone = _rebound(recorded, tmp_path, pin=True)
    layout = RunLayout.for_state_dir(tmp_path / "state", recorded.run_id)
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_bytes(layout.plan_path.read_bytes())
    layout.plan_path.unlink()
    layout.plan_path.symlink_to(elsewhere)
    badge = badge_for(clone)
    assert badge.text == "unverified: not checked" and "cannot be read" in badge.reason


@pytest.mark.parametrize("verified", [False, True])
@pytest.mark.parametrize("status", [PASS, FAIL, NOT_CHECKED, NOT_RECORDED, NOT_APPLICABLE, "other"])
def test_only_a_passing_receipt_in_a_full_verify_ever_reads_verified(
    status: str, verified: bool
) -> None:
    badge = badge_of_receipt(ReceiptLine(status, "why", DIGEST), verified=verified)
    assert (badge.text == "verified") is (status == PASS and verified)
    assert (badge.receipt_digest == DIGEST) is (status == PASS)
    if status == PASS and not verified:
        assert badge.text == RECEIPT_ONLY
