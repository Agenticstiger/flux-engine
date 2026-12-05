# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim verify`` takes a plan's ``clone`` member as one closed shape, or refuses the run directory.

A run directory written by ``clone export`` has a top-level ``clone`` member in its plan. Verify
leaves the golden leg out for that run, so a member that only looks like one must not be enough:
anything that is not the closed shape (``cloneId``, ``head`` and ``genesis`` digests, ``through`` a
whole number from 1 and the leaf format) is a plan that does not hold (``FLX-2102``), never a skipped
golden leg.

When a golden record exists for the simulation, an export is held to it as the run it continues: its
``genesis`` is the record's run digest, and only the emits the bundle continues may differ.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import pytest

from flux_engine.core.digest import build_plan_digest, digest_of_document
from flux_engine.stages.layout import RunLayout, run_id_for
from flux_engine.stages.run import run
from flux_engine.stages.verify import verify

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]
SMALL_BUNDLE = REPO_ROOT / "tests" / "fixtures" / "telco-fidelity-small"
DIGEST = "sha256:" + "ab" * 32

GOOD: Dict[str, Any] = {
    "cloneId": DIGEST,
    "through": 3,
    "head": "sha256:" + "cd" * 32,
    "leaf": "flux-clone-leaf/1",
    "genesis": "sha256:" + "ef" * 32,
}


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    base = tmp_path_factory.mktemp("clone-member")
    state = base / ".flux"
    applied = run(SMALL_BUNDLE, state_dir=state)
    assert applied.exit_code == 0, applied.stderr
    layout = RunLayout.for_state_dir(state, str(applied.artifacts["plan"]["run_id"]))
    return {"state": state, "layout": layout}


def _with_member(
    recorded: Dict[str, Any],
    tmp_path: Path,
    change: Callable[[Dict[str, Any]], None],
    *,
    components: Optional[Callable[[Dict[str, Any]], None]] = None,
    golden: bool = False,
) -> Any:
    """Verify a copy of the recorded run whose plan was changed by *change*, every binding made again.

    *components* changes the run digest's components too; *golden* records the recorded run as the
    golden baseline first.
    """
    state = tmp_path / ".flux"
    old: RunLayout = recorded["layout"]
    plan = json.loads(old.plan_path.read_text("utf-8"))
    change(plan)
    digest = build_plan_digest(plan).ref.value
    plan["planDigest"] = digest
    layout = RunLayout.for_state_dir(state, run_id_for(digest))
    shutil.copytree(old.run_dir, layout.run_dir)
    if golden:
        first = RunLayout.for_state_dir(state, old.run_id)
        shutil.copytree(old.run_dir, first.run_dir)
        made = verify(
            SMALL_BUNDLE,
            run_id=old.run_id,
            state_dir=state,
            update_golden=True,
            reason="a clone export is checked against this",
        )
        assert made.exit_code == 0, made.stderr
    layout.plan_path.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n", "utf-8")
    run_digest_document = json.loads(layout.run_digest_path.read_text("utf-8"))
    run_digest_document["planDigest"] = digest
    if components is not None:
        components(run_digest_document["components"])
    layout.run_digest_path.write_text(
        json.dumps(run_digest_document, indent=2, sort_keys=True) + "\n", "utf-8"
    )
    receipt = json.loads(layout.receipt_path.read_text("utf-8"))
    receipt.update(
        {
            "runId": layout.run_id,
            "planDigest": digest,
            "runDigest": digest_of_document(run_digest_document, subject="runDigest").value,
        }
    )
    layout.receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", "utf-8")
    return verify(SMALL_BUNDLE, run_id=layout.run_id, state_dir=state)


def test_the_closed_shape_is_a_clone_export_and_its_golden_leg_is_left_out(
    recorded: Dict[str, Any], tmp_path: Path
) -> None:
    result = _with_member(recorded, tmp_path, lambda plan: plan.__setitem__("clone", dict(GOOD)))
    assert result.exit_code == 0, result.stderr
    assert "not this run's: a clone export" in result.stdout


def _drop(key: str) -> Callable[[Dict[str, Any]], None]:
    return lambda member: member.pop(key)


def _set(key: str, value: Any) -> Callable[[Dict[str, Any]], None]:
    return lambda member: member.__setitem__(key, value)


BAD: Dict[str, Any] = {
    "empty": {},
    "other keys": {"anything": 1},
    "no cloneId": _drop("cloneId"),
    "no head": _drop("head"),
    "no through": _drop("through"),
    "no leaf": _drop("leaf"),
    "no genesis": _drop("genesis"),
    "genesis not a digest": _set("genesis", "nope"),
    "genesis upper case": _set("genesis", "sha256:" + "EF" * 32),
    "genesis not a string": _set("genesis", 5),
    "an extra key": _set("extra", "x"),
    "cloneId not a digest": _set("cloneId", "nope"),
    "cloneId upper case": _set("cloneId", "sha256:" + "AB" * 32),
    "head not a string": _set("head", 5),
    "through zero": _set("through", 0),
    "through negative": _set("through", -1),
    "through a bool": _set("through", True),
    "through a string": _set("through", "3"),
    "another leaf format": _set("leaf", "flux-clone-leaf/2"),
    "a string": "a string",
    "null": None,
    "a list": [],
    "a number": 7,
}


@pytest.mark.parametrize("case", sorted(BAD))
def test_a_clone_member_that_is_not_the_closed_shape_is_a_plan_that_does_not_hold(
    recorded: Dict[str, Any], tmp_path: Path, case: str
) -> None:
    bad = BAD[case]

    def change(plan: Dict[str, Any]) -> None:
        if callable(bad):
            member = dict(GOOD)
            bad(member)
            plan["clone"] = member
        else:
            plan["clone"] = bad

    result = verify_with(recorded, tmp_path, change)
    assert result.exit_code == 1
    assert result.error_code == "FLX-2102"
    assert "clone" in result.stderr
    assert "golden" not in result.artifacts


def verify_with(
    recorded: Dict[str, Any], tmp_path: Path, change: Callable[[Dict[str, Any]], None]
) -> Any:
    return _with_member(recorded, tmp_path, change)


# -- an export is held to the golden record of the run it continues ----------------------------------


def _genesis(recorded: Dict[str, Any]) -> str:
    layout: RunLayout = recorded["layout"]
    document = json.loads(layout.run_digest_path.read_text("utf-8"))
    return digest_of_document(document, subject="runDigest").value


def _member_of(recorded: Dict[str, Any], **changes: Any) -> Callable[[Dict[str, Any]], None]:
    def change(plan: Dict[str, Any]) -> None:
        plan["clone"] = {**GOOD, "genesis": _genesis(recorded), **changes}

    return change


def _first_emit(components: Dict[str, Any]) -> str:
    return str(sorted(components["emits"])[0])


def test_an_export_of_the_golden_run_with_nothing_moved_holds(
    recorded: Dict[str, Any], tmp_path: Path
) -> None:
    result = _with_member(recorded, tmp_path, _member_of(recorded), golden=True)
    assert result.exit_code == 0, result.stderr
    golden = result.artifacts["golden"]
    assert golden["reproducibility"] == "reproducible"
    assert "clone export" in golden["reason"]


def test_an_export_without_a_golden_record_says_so_and_is_not_a_failure(
    recorded: Dict[str, Any], tmp_path: Path
) -> None:
    result = _with_member(recorded, tmp_path, _member_of(recorded))
    assert result.exit_code == 0, result.stderr
    assert result.artifacts["golden"]["reproducibility"] == "not-checked"
    assert "not this run's: a clone export" in result.stdout


def test_a_genesis_that_is_not_the_golden_records_run_is_not_reproducible(
    recorded: Dict[str, Any], tmp_path: Path
) -> None:
    other = _member_of(recorded, genesis="sha256:" + "01" * 32)
    result = _with_member(recorded, tmp_path, other, golden=True)
    assert result.exit_code == 1
    golden = result.artifacts["golden"]
    assert golden["reproducibility"] == "not-reproducible"
    assert golden["movedComponents"] == ["clone.genesis"]


def test_a_moved_emit_the_bundle_does_not_continue_is_not_reproducible(
    recorded: Dict[str, Any], tmp_path: Path
) -> None:
    def move(components: Dict[str, Any]) -> None:
        components["emits"][_first_emit(components)] = "sha256:" + "02" * 32

    result = _with_member(recorded, tmp_path, _member_of(recorded), components=move, golden=True)
    assert result.exit_code == 1
    golden = result.artifacts["golden"]
    assert golden["reproducibility"] == "not-reproducible"
    assert any(name.startswith("emits.") for name in golden["movedComponents"])


@pytest.mark.parametrize("name", ["population", "events", "delivery", "assignment", "decisions"])
def test_a_moved_component_that_is_not_an_emit_is_not_reproducible(
    recorded: Dict[str, Any], tmp_path: Path, name: str
) -> None:
    layout: RunLayout = recorded["layout"]
    held = json.loads(layout.run_digest_path.read_text("utf-8"))["components"]
    if name not in held:
        pytest.skip(f"the run digest has no {name} component")

    def move(components: Dict[str, Any]) -> None:
        components[name] = "sha256:" + "03" * 32

    result = _with_member(recorded, tmp_path, _member_of(recorded), components=move, golden=True)
    assert result.exit_code == 1
    assert name in result.artifacts["golden"]["movedComponents"]
