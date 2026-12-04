# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A history released with noise, from a profile to a bundle whose bytes are pinned.

``tests/fixtures/noisy-history`` holds the gym tiers contract and two profiles of format 1-2-0
whose history members carry Gaussian noise of scale 40, and whose end column publishes its count
alone. In ``merged-lengths`` the version lengths are spread over twelve bins, each inside the
noise, which ``init`` reads together; in ``withheld-lengths`` the release withholds them, and
``init`` draws them over the days an entity's versions share. Every file the bundle holds and the
ledger are pinned by their sha256, so a change to how a noisy history is read shows here.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Dict

import pytest

from flux_engine.cli._init import run_init
from flux_engine.stages.plan import plan

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("beyond_the_lifetime_budget")]

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "noisy-history"

_SHARED = {
    "persona.flux.yml": "87c142930f93df2049f288ddc27d4c3154bdacb5d7f709dcac0008a82c44bd10",
    # A private release's request asks the history with init's default weights (request format 1-4-0).
    "requests/assumptions.profile-request.yml": (
        "3ba692f06ed4b90f2896fc46c2b48d142e3a127481fb1072c6e9631232e4bcc8"
    ),
    "tiers.fluid.yaml": "07e205aea1a33be4635a58caa632e3924d5ca72c2d6ae873af423383de794f6f",
    "world.flux.yml": "24d3a3ccbfa14f76aed0ba614366a82c0d563d36e0ba7751b431a822bd3a5a2e",
}

#: sha256 of each file of the bundle, then of the ledger (its JSON with sorted keys), by profile.
PINNED = {
    "merged-lengths": (
        {
            **_SHARED,
            "simulation.flux.yml": (
                "71ba44e62632befc558b5848b0659704266e2692d6152ba3038a72989963941c"
            ),
        },
        "878ba2ac102e8c100f58b94bbd2c3841cdeed6034a14af365b33ec18e5a8f1fc",
    ),
    "withheld-lengths": (
        {
            **_SHARED,
            "simulation.flux.yml": (
                "e99bfe7060b74bfe1564aef6767d1487ea330306b2c6f0b9253a6a8dfb600fb6"
            ),
        },
        "65a4644cc13e39bc2898670953937686f7899fd55562718c68b1b9e7f05cbb71",
    ),
}


def _digests(bundle: Path) -> Dict[str, str]:
    return {
        path.relative_to(bundle).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(bundle.rglob("*"))
        if path.is_file()
    }


@pytest.mark.parametrize("name", sorted(PINNED))
def test_the_bundle_of_a_noisy_history_keeps_its_bytes(tmp_path: Path, name: str) -> None:
    profile = f"{name}.profile.json"
    for each in ("tiers.fluid.yaml", profile):
        shutil.copy(FIXTURE / each, tmp_path / each)
    result = run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "tiers.fluid.yaml"),
        profile=str(tmp_path / profile),
    )
    assert result.exit_code == 0, result.stderr
    files, ledger = PINNED[name]
    assert _digests(tmp_path / "bundle") == files
    text = json.dumps(result.artifacts["ledger"], sort_keys=True)
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == ledger
    planned = plan(
        tmp_path / "bundle", state_dir=tmp_path / "state", profile=tmp_path / profile, stage=False
    )
    assert planned.success, planned.stderr
