# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Each noisy part keeps the sensitivity it was checked at, so a ledger can recompute its loss."""

from __future__ import annotations

from fractions import Fraction

import pytest

from flux_stats.noise import read_accounting, read_noise

ACCOUNT = read_accounting(
    {
        "measure": "zeroConcentratedDP",
        "privacyLoss": {"rho": "1"},
        "privacyUnit": {"expose": "members"},
    },
    "privacy",
)


@pytest.mark.parametrize("mechanism", ["gaussian", "discreteGaussian", "laplace"])
def test_a_part_keeps_the_sensitivity_it_was_checked_at(mechanism: str) -> None:
    noise = read_noise(
        {"mechanism": mechanism, "scale": "6", "privacyLoss": {"rho": "0.5"}},
        "noise",
        ACCOUNT,
        l1=Fraction(2),
        l2_squared=Fraction(4),
    )
    assert noise.l1 == Fraction(2)
    assert noise.l2_squared == Fraction(4)
