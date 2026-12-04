# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``ship`` of a bundle whose contract holds a number with a fraction.

The engine reads a contract exactly, so ``completenessTarget: 0.95`` is a ``Decimal``, and the run
directory's copy of the contract (``fidelity-input-<exposeId>.json``) is canonical JSON, which
writes a ``Decimal`` as a string. The digest a seam attestation records is the specification's, so
ship takes the contract's digest from the bundle's own contract, read exactly, and holds the run
directory's copy to the bundle's by canonical form. These tests fail when ship digests the copy.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Set

import pytest

from flux_engine.stages.apply import apply
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.ship import ship
from tests.bundles import repin_contract

from .conftest import FIXTURE_BUNDLE

pytestmark = pytest.mark.integration

EXPOSE_ID = "payment_recovery_moment"
PRODUCT = "telco.gold.payment_recovery_moment"
CONTRACT = "payment-recovery.fluid.yml"


def _decimal_bundle(tmp_path: Path) -> Path:
    """The small starter bundle with a ``qos`` block under its expose, pinned to the new contract."""
    import shutil

    target = tmp_path / "bundle"
    shutil.copytree(FIXTURE_BUNDLE, target)
    (target / "flux-manifest.json").unlink(missing_ok=True)
    contract = target / CONTRACT
    text = contract.read_text("utf-8")
    anchor = "    kind: stream\n"
    assert text.count(anchor) == 1, "the starter contract changed shape"
    contract.write_text(
        text.replace(anchor, anchor + "    qos:\n      completenessTarget: 0.95\n"), "utf-8"
    )
    repin_contract(contract, target / "simulation.flux.yml", PRODUCT)
    return target


def _slice_uri(layout: RunLayout, tmp_path: Path) -> str:
    """A committed slice made of the run's own rows, so the gate reaches EMIT."""
    attestation = json.loads(layout.seam_attestation_path(EXPOSE_ID).read_text(encoding="utf-8"))
    rows = [
        dict(zip(attestation["columns"], json.loads(line), strict=True))
        for line in layout.emit_path(EXPOSE_ID).read_text(encoding="utf-8").splitlines()
        if line
    ]
    path = tmp_path / "slice.ndjson"
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return f"file://{path}"


def _ship(bundle: Path, layout: RunLayout, tmp_path: Path) -> object:
    return ship(
        bundle,
        run_id=layout.run_id,
        out_dir=tmp_path / "dist",
        state_dir=layout.state_dir,
        committed_slice={EXPOSE_ID: _slice_uri(layout, tmp_path)},
    )


def _applied(bundle: Path, tmp_path: Path) -> RunLayout:
    result = apply(bundle, state_dir=tmp_path / ".flux")
    assert result.success, result.stderr
    return RunLayout.for_state_dir(tmp_path / ".flux", str(result.artifacts["run_id"]))


def _checks(result: object) -> Dict[str, bool]:
    return {
        check["check"]: check["passed"]
        for check in result.artifacts["decisions"][EXPOSE_ID]["checks"]  # type: ignore[attr-defined]
    }


def _failed(result: object) -> Set[str]:
    return {name for name, passed in _checks(result).items() if not passed}


def test_a_contract_with_a_decimal_ships(tmp_path: Path) -> None:
    bundle = _decimal_bundle(tmp_path)
    layout = _applied(bundle, tmp_path)
    run_directory_copy = json.loads(
        layout.fidelity_input_path(EXPOSE_ID).read_text(encoding="utf-8")
    )["contract"]
    held = run_directory_copy["exposes"][0]["qos"]["completenessTarget"]
    assert held == "0.95", "the run directory writes a decimal as a string"

    result = _ship(bundle, layout, tmp_path)

    assert result.success, result.stderr  # type: ignore[attr-defined]
    checks = _checks(result)
    assert checks["contract.digest"] is True
    assert checks["contract.inBundle"] is True


def _binding(bundle: Path, layout: RunLayout) -> Dict[str, bool]:
    """``ship``'s binding checks, run on the run's own records against *bundle* as it stands now."""
    from types import SimpleNamespace

    from flux_engine.stages.ship import _binding_checks

    fidelity_input = json.loads(layout.fidelity_input_path(EXPOSE_ID).read_text(encoding="utf-8"))
    attestation = json.loads(layout.seam_attestation_path(EXPOSE_ID).read_text(encoding="utf-8"))
    planned = json.loads(layout.plan_path.read_text(encoding="utf-8"))["emits"][EXPOSE_ID]
    checks = _binding_checks(
        bundle,
        SimpleNamespace(h=SimpleNamespace(value=planned["H"])),
        fidelity_input["contract"],
        attestation,
        planned,
        planned["G"],
    )
    return {check.name: check.passed for check in checks}


def test_a_bundle_contract_respelled_with_the_same_number_is_not_the_attested_file(
    tmp_path: Path,
) -> None:
    """0.95 and 0.950 are one number to the specification's digest, and two files."""
    bundle = _decimal_bundle(tmp_path)
    layout = _applied(bundle, tmp_path)
    assert all(_binding(bundle, layout).values())

    contract = bundle / CONTRACT
    text = contract.read_text("utf-8")
    assert text.count("0.95\n") == 1
    contract.write_text(text.replace("0.95\n", "0.950\n"), "utf-8")

    checks = _binding(bundle, layout)
    assert checks["contract.inBundle"] is False
    assert checks["contract.digest"] is False

    # The same respelling, shipped: refused before the gate, by the digest of the bundle's files.
    result = _ship(bundle, layout, tmp_path)
    assert result.exit_code == 1  # type: ignore[attr-defined]
    assert not (tmp_path / "dist").exists()


def test_a_run_directory_contract_that_is_not_the_bundles_is_withheld(tmp_path: Path) -> None:
    """The copy in the run directory is held to the bundle's own, whatever digest it would give."""
    bundle = _decimal_bundle(tmp_path)
    layout = _applied(bundle, tmp_path)
    path = layout.fidelity_input_path(EXPOSE_ID)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["contract"]["exposes"][0]["qos"]["completenessTarget"] = "0.5"
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    result = _ship(bundle, layout, tmp_path)

    assert result.exit_code == 1  # type: ignore[attr-defined]
    assert "contract.digest" in _failed(result)
