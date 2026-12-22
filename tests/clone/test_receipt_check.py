# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The privacy receipt chain of a clone's run (``flux_engine.clone.receipt_check``).

The trees here are small run directories made by hand with the engine's own digest functions, so each
link of the chain can be broken alone: the run digest against the genesis, the plan against the run
digest, the run digest's receipt key against the plan's, and the receipt file against that key.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from flux_engine.clone import receipt_check as chain
from flux_engine.clone.receipt_check import (
    FAIL,
    NOT_APPLICABLE,
    NOT_CHECKED,
    NOT_RECORDED,
    PASS,
    RECEIPT_LIMIT,
    ChainUnreadable,
    check_receipt,
    read_genesis,
)
from flux_engine.core.digest import build_plan_digest, digest_of_document
from flux_engine.governance.ledger_receipt import receipt_digest
from flux_engine.stages.layout import RunLayout, run_id_for
from flux_engine.stages.plan import PROFILE_PIN_KEY

PIN = "sha256:" + "a" * 64
RECEIPT: Dict[str, Any] = {"receiptFormat": "1-0-0", "budget": {}, "mechanisms": [], "ledgers": []}


@dataclass(frozen=True)
class Tree:
    """A recorded run's files in a state directory, and the digest a clone's genesis leaf would hold."""

    state: Path
    run_id: str
    genesis: str
    layout: RunLayout


def _write(path: Path, document: Any) -> None:
    path.write_text(json.dumps(document), encoding="utf-8")


def _tree(
    where: Path,
    *,
    pinned: bool = True,
    receipt: Optional[Dict[str, Any]] = RECEIPT,
) -> Tree:
    """A run that pins a profile (or not) and records *receipt* (or none), every link bound."""
    plan: Dict[str, Any] = {"kernelVersion": "k", "simulationId": "sim"}
    if pinned:
        plan[PROFILE_PIN_KEY] = PIN
    key = None if receipt is None else receipt_digest(receipt)
    if key is not None:
        plan["privacyReceipt"] = key
    plan["planDigest"] = build_plan_digest(plan).ref.value
    run_id = run_id_for(plan["planDigest"])
    layout = RunLayout.for_state_dir(where / "state", run_id)
    layout.run_dir.mkdir(parents=True)
    _write(layout.plan_path, plan)
    run_digest: Dict[str, Any] = {"planDigest": plan["planDigest"], "kernelVersion": "k"}
    if key is not None:
        run_digest["privacyReceipt"] = key
        _write(layout.privacy_receipt_path, receipt)
    _write(layout.run_digest_path, run_digest)
    genesis = digest_of_document(run_digest, subject="runDigest").value
    return Tree(where / "state", run_id, genesis, layout)


def _check(tree: Tree, genesis: Optional[str] = None) -> Any:
    return check_receipt(tree.state, tree.run_id, tree.genesis if genesis is None else genesis)


def _edit(path: Path, **members: Any) -> None:
    document = json.loads(path.read_text("utf-8"))
    document.update(members)
    _write(path, document)


def test_a_run_that_records_a_receipt_whose_links_hold_passes(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    line = _check(tree)
    assert line.status == PASS
    assert line.digest == receipt_digest(RECEIPT)
    assert line.as_document() == {
        "status": "pass",
        "detail": f"the receipt is the one the run names: {line.digest}",
        "digest": line.digest,
    }


def test_a_run_that_pins_no_profile_is_not_applicable(tmp_path: Path) -> None:
    line = _check(_tree(tmp_path, pinned=False, receipt=None))
    assert line.status == NOT_APPLICABLE and line.digest is None
    assert "pins no profile" in line.detail


def test_a_pinned_run_with_no_receipt_is_not_recorded_and_never_a_pass(tmp_path: Path) -> None:
    line = _check(_tree(tmp_path, receipt=None))
    assert line.status == NOT_RECORDED and line.digest is None
    assert line.detail.startswith("none recorded")


def test_a_digest_file_that_is_not_the_genesis_fails(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    line = _check(tree, genesis="sha256:" + "0" * 64)
    assert line.status == FAIL and "genesis" in line.detail and line.digest is None


def test_a_plan_edited_after_it_was_digested_fails(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    _edit(tree.layout.plan_path, simulationId="another")
    line = _check(tree)
    assert line.status == FAIL and "plan" in line.detail


def test_a_plan_that_hides_its_pin_fails_and_is_not_applicable(tmp_path: Path) -> None:
    tree = _tree(tmp_path, receipt=None)
    plan = json.loads(tree.layout.plan_path.read_text("utf-8"))
    del plan[PROFILE_PIN_KEY]
    _write(tree.layout.plan_path, plan)
    assert _check(tree).status == FAIL


def test_a_plan_that_names_another_run_digest_file_fails(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    plan = json.loads(tree.layout.plan_path.read_text("utf-8"))
    plan["simulationId"] = "elsewhere"
    plan["planDigest"] = build_plan_digest(plan).ref.value
    _write(tree.layout.plan_path, plan)
    line = _check(tree)
    assert line.status == FAIL and "plan" in line.detail


def test_a_run_digest_that_names_a_receipt_the_plan_does_not_fails(tmp_path: Path) -> None:
    tree = _tree(tmp_path, receipt=None)
    _edit(tree.layout.run_digest_path, privacyReceipt=receipt_digest(RECEIPT))
    genesis = digest_of_document(
        json.loads(tree.layout.run_digest_path.read_text("utf-8")), subject="runDigest"
    ).value
    line = _check(tree, genesis=genesis)
    assert line.status == FAIL and "does not" in line.detail


def test_a_run_digest_that_names_another_receipt_fails(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    _edit(tree.layout.run_digest_path, privacyReceipt="sha256:" + "b" * 64)
    genesis = digest_of_document(
        json.loads(tree.layout.run_digest_path.read_text("utf-8")), subject="runDigest"
    ).value
    line = _check(tree, genesis=genesis)
    assert line.status == FAIL and "does not name the receipt" in line.detail


def test_a_receipt_edited_after_the_plan_named_it_fails(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    _write(tree.layout.privacy_receipt_path, {**RECEIPT, "mechanisms": ["laplace"]})
    line = _check(tree)
    assert line.status == FAIL and "does not hash" in line.detail and line.digest is None


def test_a_receipt_holding_a_value_the_canonical_form_cannot_hold_fails(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    tree.layout.privacy_receipt_path.write_text('{"budget": NaN}', encoding="utf-8")
    assert _check(tree).status == FAIL


def test_a_receipt_that_is_missing_is_not_checked(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    tree.layout.privacy_receipt_path.unlink()
    line = _check(tree)
    assert line.status == NOT_CHECKED and "privacy receipt is not there" in line.detail


def test_a_receipt_that_writes_a_key_twice_is_not_checked(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    tree.layout.privacy_receipt_path.write_text('{"a": 1, "a": 2}', encoding="utf-8")
    line = _check(tree)
    assert line.status == NOT_CHECKED and "readable JSON object" in line.detail


def test_a_receipt_that_is_a_link_is_not_followed(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_bytes(tree.layout.privacy_receipt_path.read_bytes())
    tree.layout.privacy_receipt_path.unlink()
    tree.layout.privacy_receipt_path.symlink_to(elsewhere)
    assert _check(tree).status == NOT_CHECKED


def test_a_file_above_the_cap_is_not_read(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    os.truncate(tree.layout.privacy_receipt_path, RECEIPT_LIMIT + 1)
    line = _check(tree)
    assert line.status == NOT_CHECKED and "above 16 MiB" in line.detail


def test_a_plan_above_the_cap_is_not_read(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    os.truncate(tree.layout.plan_path, RECEIPT_LIMIT + 1)
    line = _check(tree)
    assert line.status == NOT_CHECKED and "the run's plan is above 16 MiB" in line.detail


def test_a_plan_that_is_not_an_object_is_not_checked(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    tree.layout.plan_path.write_text("[1, 2]", encoding="utf-8")
    line = _check(tree)
    assert line.status == NOT_CHECKED and "readable JSON object" in line.detail


def test_a_state_directory_that_is_gone_is_not_checked(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    assert check_receipt(tmp_path / "nowhere", tree.run_id, tree.genesis).status == NOT_CHECKED


def test_a_run_id_that_is_not_one_is_not_checked(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    line = check_receipt(tree.state, "../elsewhere", tree.genesis)
    assert line.status == NOT_CHECKED


def test_no_status_but_a_pass_carries_a_digest(tmp_path: Path) -> None:
    broken = _tree(tmp_path / "a")
    _write(broken.layout.privacy_receipt_path, {**RECEIPT, "mechanisms": ["laplace"]})
    lines = [
        _check(_tree(tmp_path / "b", pinned=False, receipt=None)),
        _check(_tree(tmp_path / "c", receipt=None)),
        _check(broken),
        check_receipt(tmp_path / "nowhere", "0" * 16, "sha256:" + "0" * 64),
    ]
    assert [line.digest for line in lines] == [None] * 4
    assert all("digest" not in line.as_document() for line in lines)


def test_a_file_changed_after_a_check_is_hashed_again(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    assert _check(tree).status == PASS
    held = tree.layout.privacy_receipt_path.read_bytes()
    _write(tree.layout.privacy_receipt_path, {**RECEIPT, "mechanisms": ["laplace"]})
    assert _check(tree).status == FAIL
    tree.layout.privacy_receipt_path.write_bytes(held)
    assert _check(tree).status == PASS


def test_what_a_check_keeps_of_the_files_it_hashed_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chain, "_MEMO_LIMIT", 2)
    for number in range(4):
        tree = _tree(tmp_path / str(number), receipt={**RECEIPT, "mechanisms": [str(number)]})
        assert _check(tree).status == PASS
    assert len(chain._MEMO) <= 2


def _manifest_of(where: Path, text: str) -> Path:
    """A directory whose ``clone.json`` holds *text*."""
    (where / "clone.json").write_text(text, encoding="utf-8")
    return where


def test_the_genesis_of_a_clone_is_read_from_its_manifest(tmp_path: Path) -> None:
    held = _manifest_of(tmp_path, json.dumps({"genesis": "sha256:" + "c" * 64}))
    assert read_genesis(held) == "sha256:" + "c" * 64


@pytest.mark.parametrize(
    "text",
    ["[]", '{"genesis": 3}', '{"genesis": "md5:abc"}', "{", '{"genesis": "a", "genesis": "b"}'],
)
def test_a_manifest_that_names_no_genesis_is_not_read(tmp_path: Path, text: str) -> None:
    with pytest.raises(ChainUnreadable):
        read_genesis(_manifest_of(tmp_path, text))


def test_the_check_loads_no_ledger_module_for_a_run_with_no_receipt(tmp_path: Path) -> None:
    import subprocess
    import sys

    tree = _tree(tmp_path, receipt=None)
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from flux_engine.clone.receipt_check import check_receipt\n"
        f"line = check_receipt(Path({str(tree.state)!r}), {tree.run_id!r}, {tree.genesis!r})\n"
        "assert line.status == 'not-recorded', line\n"
        "assert 'flux_engine.governance.ledger_receipt' not in sys.modules\n"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_the_chain_module_exports_its_statuses() -> None:
    assert {
        chain.PASS,
        chain.FAIL,
        chain.NOT_RECORDED,
        chain.NOT_APPLICABLE,
        chain.NOT_CHECKED,
    } == {
        "pass",
        "fail",
        "not-recorded",
        "not-applicable",
        "not-checked",
    }
