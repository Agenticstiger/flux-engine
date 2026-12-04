# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A contract holding a decimal is digested as the specification digests it.

The bundle validator reads the contract copy with its own YAML load, where ``0.95`` is a number,
and digests it with RFC 8785. The engine reads the contract exactly, where ``0.95`` is a
``Decimal``, and its canonical form spells a ``Decimal`` as a string, so a contract with a
decimal in it digested to another value and ``fluxsim init`` refused its own bundle. Pinned here,
for a contract whose ``orders`` table declares ``qos.completenessTarget``:

* ``init`` writes a bundle the validator accepts, and the bundle plans, runs and verifies;
* the digest in the Simulation is the one the validator computes for the written copy.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from flux_spec.validate import canonical_digest, load_yaml_docs

from flux_engine.stages.run import run
from tests.bundles import init_from_texts

from .test_children import BINS, CONTRACT, PARENTS, _histogram, _mean, _profile

pytestmark = pytest.mark.integration

_ORDERS = "  - exposeId: orders\n    kind: table\n"


def _with_target(target: str) -> str:
    assert CONTRACT.count(_ORDERS) == 1
    return CONTRACT.replace(_ORDERS, _ORDERS + f"    qos:\n      completenessTarget: {target}\n", 1)


@pytest.mark.parametrize("target", ["0.95", "1.0", "0.50", "0.9", "9.5e-1"])
def test_a_contract_with_a_decimal_inits_plans_runs_and_verifies(
    tmp_path: Path, target: str
) -> None:
    profile = _profile([_histogram(BINS, PARENTS, 1000), _mean(5000, 1000)])
    result = init_from_texts(
        tmp_path, _with_target(target), profile, ("shop.fluid.yaml", "shop.profile.json")
    )
    assert result.exit_code == 0, result.stderr
    outcome = run(
        tmp_path / "bundle",
        state_dir=tmp_path / "state",
        profile=tmp_path / "shop.profile.json",
        verify=True,
    )
    assert outcome.success, outcome.stderr


def test_the_digest_in_the_simulation_is_the_validator_s(tmp_path: Path) -> None:
    profile = _profile([_histogram(BINS, PARENTS, 1000), _mean(5000, 1000)])
    result = init_from_texts(
        tmp_path, _with_target("0.95"), profile, ("shop.fluid.yaml", "shop.profile.json")
    )
    assert result.exit_code == 0, result.stderr
    bundle = tmp_path / "bundle"
    copy = next(bundle.glob("*.fluid.y*ml"))
    documents, error = load_yaml_docs(copy)
    assert error is None
    simulation: Any = yaml.safe_load((bundle / "simulation.flux.yml").read_text("utf-8"))
    emits = simulation["spec"]["emits"]
    assert len(emits) == 2
    for emit in emits:
        assert emit["provenance"]["contractDigest"] == "sha256:" + canonical_digest(documents[0])
