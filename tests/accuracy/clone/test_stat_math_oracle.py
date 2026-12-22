# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The statistics of the window lines of ``clone verify`` against SciPy (``flux_engine.clone.stat_math``).

SciPy is the oracle and never a dependency of the engine: it is in the ``accuracy`` group only.

Pass criteria, deterministic (no sampling):

* ``chi2_sf(x, df)`` is within a relative ``1e-8`` of ``scipy.stats.chi2.sf`` for ``df`` from 1 to
  ``10**6`` and ``x`` from 0 to far into the tail, where SciPy's own value is above ``1e-300``; where it is
  below, the engine's is below ``1e-250``;
* every value is a finite float in ``[0, 1]``, on the grid and on arguments SciPy refuses;
* ``upper_normal_score`` is within ``1e-8`` of ``scipy.special.ndtri`` on a log grid of probabilities;
* ``g_statistic`` is within a relative ``1e-12`` of ``scipy.stats.power_divergence(lambda_="log-likelihood")``.
"""

from __future__ import annotations

from tests.accuracy.harness.deps import require

require("scipy")

import math  # noqa: E402
from typing import List  # noqa: E402

import numpy as np  # noqa: E402
from scipy import special, stats  # noqa: E402

from flux_engine.clone.stat_math import chi2_sf, g_statistic, upper_normal_score  # noqa: E402
from tests.accuracy.harness.record import ResultLog  # noqa: E402

FAMILY = "clone-stat-math"
RELATIVE = 1e-8
DEGREES = [1, 2, 3, 4, 5, 7, 10, 30, 100, 1_000, 10_000, 100_000, 1_000_000]
FRACTIONS = [0.0, 1e-3, 0.1, 0.5, 0.9, 1.0, 1.1, 1.5, 2.0, 5.0, 20.0, 100.0]


def test_the_chi_square_tail_matches_scipy_over_the_grid(accuracy_log: ResultLog) -> None:
    worst, cases, in_tail = 0.0, 0, 0
    for df in DEGREES:
        for fraction in FRACTIONS:
            for x in {df * fraction, df * fraction + 3.0, df * fraction * 1.0001}:
                got, wanted = chi2_sf(x, df), float(stats.chi2.sf(x, df))
                assert math.isfinite(got) and 0.0 <= got <= 1.0
                cases += 1
                if wanted > 1e-300:
                    worst = max(worst, abs(got - wanted) / wanted)
                else:
                    in_tail += 1
                    assert got < 1e-250, (x, df, got)
    accuracy_log.record(
        family=FAMILY,
        case="chi2_sf",
        criterion=f"relative error against scipy.stats.chi2.sf <= {RELATIVE:g}",
        passed=worst <= RELATIVE,
        n=cases,
        metrics={"worstRelativeError": worst, "casesBelowScipysFloor": in_tail},
    )
    assert worst <= RELATIVE


def test_the_tail_is_finite_for_arguments_scipy_refuses_or_rounds(accuracy_log: ResultLog) -> None:
    held: List[float] = []
    for df in (1, 2, 1_000, 1_000_000):
        for x in (-1e300, -1.0, 0.0, 1e-320, 1e300, 1e308, math.inf, math.nan):
            value = chi2_sf(x, df)
            held.append(value)
            assert math.isfinite(value) and 0.0 <= value <= 1.0
    accuracy_log.record(
        family=FAMILY,
        case="chi2_sf finite",
        criterion="a finite probability for every argument",
        passed=True,
        n=len(held),
    )


def test_the_normal_score_matches_ndtri(accuracy_log: ResultLog) -> None:
    worst = 0.0
    grid = np.concatenate([np.logspace(-300, -1, 300), np.linspace(0.1, 0.9, 81)[1:-1]])
    for p in grid:
        wanted = -float(special.ndtri(p))  # the upper tail: P(Z > z) = p
        worst = max(worst, abs(upper_normal_score(float(p)) - wanted) / max(1.0, abs(wanted)))
    accuracy_log.record(
        family=FAMILY,
        case="upper_normal_score",
        criterion="error against scipy.special.ndtri <= 1e-8 x max(1, |z|)",
        passed=worst <= 1e-8,
        n=len(grid),
        metrics={"worstScaledError": worst},
    )
    assert worst <= 1e-8


def test_g_matches_the_log_likelihood_ratio_of_scipy(accuracy_log: ResultLog) -> None:
    generator = np.random.default_rng(20261222)
    worst = 0.0
    for _ in range(300):
        cells = int(generator.integers(2, 12))
        expected = generator.uniform(5.0, 200.0, size=cells)
        observed = generator.poisson(expected).astype(float) + 1.0
        expected = expected * (observed.sum() / expected.sum())
        statistic, df = g_statistic(list(zip(observed.tolist(), expected.tolist(), strict=True)))
        wanted = float(
            stats.power_divergence(observed, expected, lambda_="log-likelihood").statistic
        )
        assert df == cells - 1
        worst = max(worst, abs(statistic - wanted) / max(wanted, 1e-12))
    accuracy_log.record(
        family=FAMILY,
        case="g_statistic",
        criterion="relative error against scipy.stats.power_divergence(log-likelihood) <= 1e-12",
        passed=worst <= 1e-12,
        n=300,
        seed=20261222,
        metrics={"worstRelativeError": worst},
    )
    assert worst <= 1e-12
