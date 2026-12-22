# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` reads a contract with the fields forge-cli 0.50 writes, with a profile of each tier.

The FLUID 0.7.7 preview of flux-spec 0.6.0 refused a contract's ``contributorKey``, the masking strategies
``scale``, ``shift`` and ``permute``, and a consumer's ``audience`` and ``clearance`` (``FLX-3105``).
flux-spec 0.6.1 carries the preview of forge-cli 0.50, and the engine requires that release. The fixture is
a contract with those fields and the profiles forge-cli 0.50.1 wrote for it, at the ``full`` and the
``distorted`` tier, from 1,200 synthetic rows.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from flux_engine.cli import main

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "dues-0-7-7"
CONTRACT = FIXTURE / "dues.fluid.yml"


@pytest.mark.parametrize("tier", ["full", "distorted"])
def test_init_accepts_the_fields_forge_writes_with_a_profile_of_each_tier(
    tier: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "dues"
    argv = ["init", str(target), "--contract", str(CONTRACT)]
    code = main([*argv, "--profile", str(FIXTURE / f"dues.{tier}.profile.json")])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert captured.err == ""
    assert (target / CONTRACT.name).read_bytes() == CONTRACT.read_bytes()
    assert main(["validate", str(target)]) == 0
