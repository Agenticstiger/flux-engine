# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The statistics of the window lines of ``clone verify``, from the standard library (``flux_engine.clone.stat_math``).

Closed forms and published values here; the comparison with SciPy over a wide grid is in
``tests/accuracy/clone/test_stat_math_oracle.py``.
"""

from __future__ import annotations

import math
from typing import List, Tuple

import pytest

from flux_engine.clone.stat_math import (
    MIN_EXPECTED,
    chi2_sf,
    g_statistic,
    gamma_q,
    mean_g,
    pool_cells,
    upper_normal_score,
)


@pytest.mark.parametrize(
    ("x", "df", "wanted"),
    [
        (3.841458820694124, 1, 0.05),
        (5.991464547107979, 2, 0.05),
        (7.814727903251179, 3, 0.05),
        (18.307038053275146, 10, 0.05),
        (6.6348966010212145, 1, 0.01),
    ],
)
def test_the_chi_square_tail_gives_the_published_critical_values(
    x: float, df: int, wanted: float
) -> None:
    assert chi2_sf(x, df) == pytest.approx(wanted, rel=1e-9)


@pytest.mark.parametrize("x", [0.5, 1.0, 4.0, 11.0, 30.0, 120.0])
def test_the_chi_square_tail_has_closed_forms_for_two_and_four_degrees_of_freedom(
    x: float,
) -> None:
    assert chi2_sf(x, 2) == pytest.approx(math.exp(-x / 2), rel=1e-12)
    assert chi2_sf(x, 4) == pytest.approx(math.exp(-x / 2) * (1 + x / 2), rel=1e-12)


@pytest.mark.parametrize("df", [1, 2, 3, 10, 100, 1_000, 100_000, 1_000_000])
@pytest.mark.parametrize(
    "x", [-1.0, 0.0, 1e-300, 0.5, 1.0, 1e3, 1e6, 1e12, 1e300, math.inf, math.nan]
)
def test_the_tail_is_always_a_finite_probability(x: float, df: int) -> None:
    held = chi2_sf(x, df)
    assert math.isfinite(held) and 0.0 <= held <= 1.0


@pytest.mark.parametrize("df", [1, 5, 50, 5_000])
def test_the_tail_falls_as_the_statistic_rises(df: int) -> None:
    grid = [df * factor for factor in (0.0, 0.2, 0.5, 0.9, 1.0, 1.1, 1.5, 3.0, 10.0)]
    held = [chi2_sf(x, df) for x in grid]
    assert held == sorted(held, reverse=True)


@pytest.mark.parametrize("shape", [0.0, -1.0, math.inf, math.nan])
def test_a_shape_that_is_not_above_zero_is_refused(shape: float) -> None:
    with pytest.raises(ValueError):
        gamma_q(shape, 1.0)


@pytest.mark.parametrize("df", [0, -2, True, 1.5, "3"])
def test_degrees_of_freedom_are_a_whole_number_from_one(df: object) -> None:
    with pytest.raises(ValueError):
        chi2_sf(1.0, df)  # type: ignore[arg-type]


def test_the_score_of_a_tail_is_the_normal_quantile() -> None:
    assert upper_normal_score(0.5) == pytest.approx(0.0, abs=1e-12)
    assert upper_normal_score(0.025) == pytest.approx(1.959963984540054, abs=1e-9)
    assert upper_normal_score(0.975) == pytest.approx(-1.959963984540054, abs=1e-9)
    assert upper_normal_score(1e-9) == pytest.approx(5.997807015007686, abs=1e-8)


@pytest.mark.parametrize(
    ("p", "wanted"), [(1.0, -38.0), (2.0, -38.0), (0.0, 38.0), (-1.0, 38.0), (math.nan, 0.0)]
)
def test_the_score_is_bounded_and_a_nan_is_no_evidence(p: float, wanted: float) -> None:
    assert upper_normal_score(p) == wanted


def test_the_score_falls_as_the_probability_rises() -> None:
    held = [upper_normal_score(p) for p in (1e-300, 1e-12, 1e-3, 0.1, 0.5, 0.9, 0.999)]
    assert held == sorted(held, reverse=True)


def test_g_of_cells_that_match_is_zero_and_matches_a_published_example() -> None:
    assert g_statistic([(10.0, 10.0), (20.0, 20.0)]) == (0.0, 1)
    even = 14.666666666666666
    statistic, df = g_statistic([(float(n), even) for n in (16, 18, 16, 14, 12, 12)])
    assert df == 5
    assert statistic == pytest.approx(2.0066, abs=5e-4)  # scipy.stats.power_divergence's example


def test_g_skips_a_cell_that_expects_nothing_and_saw_nothing() -> None:
    assert g_statistic([(3.0, 3.0), (0.0, 0.0), (7.0, 7.0)]) == (0.0, 1)


def test_g_of_something_the_law_gives_no_probability_is_very_large_and_finite() -> None:
    statistic, df = g_statistic([(30.0, 30.0), (5.0, 0.0)])
    assert df == 1 and 100.0 < statistic < math.inf


def _cells(*pairs: Tuple[float, float]) -> List[Tuple[str, float, float]]:
    return [(f"c{index}", seen, hoped) for index, (seen, hoped) in enumerate(pairs)]


def test_pooling_keeps_the_totals_and_gives_every_cell_the_least_it_expects() -> None:
    cells = _cells((1, 0.5), (0, 1.0), (3, 2.0), (9, 8.0), (30, 26.0), (2, 1.5))
    pooled = pool_cells(cells)
    assert sum(o for o, _ in pooled) == 45 and sum(e for _, e in pooled) == pytest.approx(39.0)
    assert all(e >= MIN_EXPECTED for _, e in pooled)


def test_pooling_does_not_depend_on_the_order_the_cells_come_in() -> None:
    cells = _cells((1, 0.5), (0, 1.0), (3, 2.0), (9, 8.0), (30, 26.0), (2, 1.5))
    assert pool_cells(cells) == pool_cells(list(reversed(cells)))
    named = [("b", 4.0, 3.0), ("a", 4.0, 3.0), ("c", 1.0, 1.0)]
    assert pool_cells(named) == pool_cells(sorted(named))


def test_a_group_that_expects_less_than_the_least_is_one_cell_and_so_no_test() -> None:
    pooled = pool_cells(_cells((1, 1.0), (2, 1.5), (0, 0.5)))
    assert pooled == [(3.0, 3.0)]
    assert g_statistic(pooled) == (0.0, 0)


def test_a_cell_the_law_gives_no_probability_is_never_pooled() -> None:
    pooled = pool_cells(_cells((20, 20.0), (9, 0.0), (0, 0.0), (1, 2.0)))
    assert (9.0, 0.0) in pooled and (21.0, 22.0) in pooled and len(pooled) == 2
    statistic, df = g_statistic(pooled)
    assert df == 1 and statistic > 100.0


def _binomial(changes: int, share: float) -> List[float]:
    return [
        math.comb(changes, k) * share**k * (1.0 - share) ** (changes - k)
        for k in range(changes + 1)
    ]


@pytest.mark.parametrize(
    ("changes", "share"), [(10, 0.5), (11, 0.46), (17, 0.7), (50, 0.1), (60, 0.5)]
)
def test_the_mean_of_g_is_the_one_every_split_of_the_changes_gives(
    changes: int, share: float
) -> None:
    expected = [changes * share, changes * (1.0 - share)]
    wanted = math.fsum(
        chance * g_statistic([(k, expected[0]), (changes - k, expected[1])])[0]
        for k, chance in enumerate(_binomial(changes, share))
    )
    assert mean_g(expected) == pytest.approx(wanted, rel=1e-9)


def test_the_mean_of_g_over_three_levels_is_the_one_every_split_gives() -> None:
    shares, changes = (0.45, 0.35, 0.2), 25
    expected = [changes * share for share in shares]
    wanted = math.fsum(
        math.comb(changes, a)
        * math.comb(changes - a, b)
        * shares[0] ** a
        * shares[1] ** b
        * shares[2] ** (changes - a - b)
        * g_statistic(list(zip((a, b, changes - a - b), expected, strict=True)))[0]
        for a in range(changes + 1)
        for b in range(changes - a + 1)
    )
    assert mean_g(expected) == pytest.approx(wanted, rel=1e-9)


def test_the_mean_of_g_is_above_its_degrees_of_freedom_at_small_counts_and_settles_on_them() -> (
    None
):
    assert mean_g([5.0, 5.0]) == pytest.approx(1.061, abs=1e-3)
    means = [mean_g([n / 2.0, n / 2.0]) for n in (10, 40, 160, 390, 410, 10_000, 10**9)]
    assert means == sorted(means, reverse=True) and means[-1] == pytest.approx(1.0, abs=1e-8)
    assert mean_g([7.0]) == mean_g([]) == 0.0


def test_the_expansion_and_the_sum_agree_where_one_takes_over_from_the_other() -> None:
    below, above = mean_g([199.999, 800.001]), mean_g([200.001, 799.999])
    assert below == pytest.approx(above, abs=2e-5)
