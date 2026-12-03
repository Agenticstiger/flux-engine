# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Post-processing of a noisy histogram before its noise floor: runs, shared totals, projection.

A cell inside the noise floor says nothing on its own, but a run of adjacent such cells can stand
clear of the noise together: a sum of ``k`` cells carries ``k`` times the variance, and the floor
of a run takes the union bound over every run a histogram of ``m`` cells holds. Members that count
the same records state one total each; their inverse-variance mean is the shared total, and a
member is projected onto it (non-negative least squares under the sum, then the largest
remainder). Everything here reads released numbers only, so it costs no privacy budget.
"""

from __future__ import annotations

import math
import random
from fractions import Fraction

import pytest

from flux_stats.noise import CONFIDENCE_EXPONENT, ceil_ln, noise_floor, variance_of
from flux_stats.noise_merging import (
    LN_FOUR_THIRDS_ABOVE,
    Run,
    merged_runs,
    pooled_total,
    project_onto_total,
    run_floor,
    spread_runs,
)


def test_a_run_of_one_cell_has_a_floor_at_least_the_cell_floor() -> None:
    for mechanism in ("gaussian", "discreteGaussian", "laplace"):
        for cells in (1, 2, 3, 12, 200):
            assert run_floor(mechanism, Fraction(10), cells, 1) >= noise_floor(
                mechanism, Fraction(10), cells
            )


def test_the_gaussian_run_floor_is_the_union_bound_over_every_run() -> None:
    cells, width, scale = 12, 4, Fraction(7)
    runs = cells * (cells + 1) // 2
    expected = math.sqrt(2 * width * 49 * (CONFIDENCE_EXPONENT + ceil_ln(runs)))
    found = run_floor("gaussian", scale, cells, width)
    assert expected <= float(found) < expected + 1e-9


def test_the_laplace_run_floor_is_the_lower_of_two_tail_bounds() -> None:
    scale = Fraction(3)
    for cells in (2, 3, 12, 100):
        runs = cells * (cells + 1) // 2
        for width in range(1, cells + 1):
            largest_term = width * scale * (CONFIDENCE_EXPONENT + ceil_ln(runs * width))
            chernoff = (
                2 * scale * (CONFIDENCE_EXPONENT + ceil_ln(runs) + width * LN_FOUR_THIRDS_ABOVE)
            )
            assert run_floor("laplace", scale, cells, width) == min(largest_term, chernoff)


def test_the_constant_stands_just_above_ln_four_thirds() -> None:
    assert math.log(4 / 3) < LN_FOUR_THIRDS_ABOVE < math.log(4 / 3) + 1e-5


def test_the_chernoff_bound_holds_for_a_sum_of_laplace_terms() -> None:
    # P(sum of k Laplace(b) > a) <= (4/3)^k e^(-a / 2b): checked against a seeded sample.
    rng = random.Random(11)
    b, k, a = 1.0, 4, 9.0
    draws = 200_000
    above = sum(
        1
        for _ in range(draws)
        if sum(rng.expovariate(1 / b) - rng.expovariate(1 / b) for _ in range(k)) > a
    )
    assert above / draws <= (4 / 3) ** k * math.exp(-a / (2 * b))


def test_laplace_cells_each_inside_the_noise_stand_clear_together() -> None:
    scale = Fraction(40)
    single = noise_floor("laplace", scale, 12)
    runs = merged_runs([single] * 12, "laplace", scale)
    assert runs and all(run.width >= 3 for run in runs)


def test_the_run_floor_refuses_a_run_wider_than_the_histogram() -> None:
    with pytest.raises(ValueError):
        run_floor("gaussian", Fraction(1), 3, 4)
    with pytest.raises(ValueError):
        run_floor("gaussian", Fraction(1), 3, 0)


def test_cells_each_inside_the_noise_stand_clear_together() -> None:
    scale = Fraction(10)
    single = noise_floor("gaussian", scale, 6)
    values = [Fraction(30)] * 6
    assert all(value <= single for value in values)
    runs = merged_runs(values, "gaussian", scale)
    assert runs and all(run.total > run_floor("gaussian", scale, 6, run.width) for run in runs)
    assert runs[0].first == 0


def test_a_cell_clear_on_its_own_is_never_merged() -> None:
    scale = Fraction(10)
    values = [Fraction(400), Fraction(1), Fraction(250)]
    assert merged_runs(values, "gaussian", scale) == ()


def test_a_stretch_that_cannot_clear_the_floor_stays_unmerged() -> None:
    values = [Fraction(400), Fraction(2), Fraction(-3), Fraction(1), Fraction(250)]
    assert merged_runs(values, "gaussian", Fraction(10)) == ()


def test_runs_grow_from_the_left_and_a_tail_inside_the_noise_is_left_out() -> None:
    scale = Fraction(10)
    floor2 = run_floor("gaussian", scale, 5, 2)
    big = floor2 / 2 + 1
    values = [big, big, big, big, Fraction(0)]
    runs = merged_runs(values, "gaussian", scale)
    assert [(run.first, run.last) for run in runs] == [(0, 1), (2, 3)]
    assert runs[0].total == 2 * big


def test_merging_reads_the_values_alone_never_their_identity() -> None:
    rng = random.Random(20261202)
    for _ in range(200):
        size = rng.randint(1, 15)
        values = [Fraction(rng.randint(-40, 90)) for _ in range(size)]
        first = merged_runs(values, "gaussian", Fraction(12))
        assert first == merged_runs(list(values), "gaussian", Fraction(12))
        for run in first:
            assert run.total == sum(values[run.first : run.last + 1])
            assert run.width >= 2


def test_a_run_spreads_its_total_over_its_cells_by_their_width() -> None:
    values = [Fraction(5), Fraction(7), Fraction(500)]
    run = Run(first=0, last=1, total=Fraction(12))
    spread = spread_runs(values, [run], [Fraction(1), Fraction(3), Fraction(1)], Fraction(100))
    assert spread == (Fraction(3), Fraction(9), Fraction(500))


def test_spreading_keeps_clear_cells_and_zeroes_the_rest() -> None:
    values = [Fraction(5), Fraction(400), Fraction(-2)]
    spread = spread_runs(values, [], [Fraction(1)] * 3, Fraction(100))
    assert spread == (Fraction(0), Fraction(400), Fraction(0))


def test_the_projection_onto_a_total_is_the_least_squares_point_that_adds_up() -> None:
    projected = project_onto_total([Fraction(5), Fraction(1), Fraction(0)], Fraction(9))
    # Raising the total adds the same amount to every cell.
    assert projected == (Fraction(6), Fraction(2), Fraction(1))


def test_the_projection_of_a_vector_that_already_adds_up_is_itself() -> None:
    values = (Fraction(400), Fraction(350), Fraction(250))
    assert project_onto_total(values, Fraction(1000)) == values


def test_the_projection_clips_a_cell_that_would_fall_below_zero() -> None:
    projected = project_onto_total([Fraction(10), Fraction(1)], Fraction(4))
    assert projected == (Fraction(4), Fraction(0))


def test_the_projection_is_the_minimum_distance_point() -> None:
    rng = random.Random(7)
    for _ in range(100):
        values = [Fraction(rng.randint(-20, 60)) for _ in range(rng.randint(1, 6))]
        total = Fraction(rng.randint(1, 200))
        best = project_onto_total(values, total)
        distance = sum((b - v) ** 2 for b, v in zip(best, values, strict=True))
        for _ in range(20):
            other = [Fraction(rng.randint(0, 50)) for _ in values]
            scale = sum(other)
            if scale == 0:
                continue
            other = [value * total / scale for value in other]
            assert distance <= sum((o - v) ** 2 for o, v in zip(other, values, strict=True))


def test_the_projection_needs_a_total_above_zero() -> None:
    with pytest.raises(ValueError):
        project_onto_total([Fraction(1)], Fraction(0))
    with pytest.raises(ValueError):
        project_onto_total([], Fraction(1))


def test_the_shared_total_weighs_each_member_by_its_inverse_variance() -> None:
    v = variance_of("gaussian", Fraction(10))
    pooled = pooled_total([(Fraction(1000), 3 * v), (Fraction(940), 6 * v)])
    assert pooled == (Fraction(1000) / 3 + Fraction(940) / 6) / (Fraction(1, 3) + Fraction(1, 6))


def test_an_exact_member_decides_the_shared_total() -> None:
    assert pooled_total([(Fraction(980), Fraction(0)), (Fraction(1000), Fraction(50))]) == 980


def test_a_shared_total_needs_a_member() -> None:
    with pytest.raises(ValueError):
        pooled_total([])


def _reference_floor(mechanism: str, scale: Fraction, cells: int, width: int) -> Fraction:
    runs = cells * (cells + 1) // 2
    if mechanism == "laplace":
        largest = scale * width * (CONFIDENCE_EXPONENT + ceil_ln(runs * width))
        chernoff = 2 * scale * (CONFIDENCE_EXPONENT + ceil_ln(runs) + width * LN_FOUR_THIRDS_ABOVE)
        return min(largest, chernoff)
    exponent = CONFIDENCE_EXPONENT + ceil_ln(runs)
    product = 2 * width * variance_of(mechanism, scale) * exponent
    places = 10**12
    root = math.isqrt(-((-product.numerator * places**2) // product.denominator))
    if root * root * product.denominator < product.numerator * places**2:
        root += 1
    return Fraction(root, places)


@pytest.mark.parametrize("mechanism", ["laplace", "gaussian"])
@pytest.mark.parametrize("scale", ["0", "0.5", "10", "60"])
def test_the_floor_of_a_run_is_the_same_at_every_width(mechanism: str, scale: str) -> None:
    for cells in (1, 2, 3, 12, 40):
        for width in range(1, cells + 1):
            expected = _reference_floor(mechanism, Fraction(scale), cells, width)
            assert run_floor(mechanism, Fraction(scale), cells, width) == expected


@pytest.mark.parametrize("mechanism", ["laplace", "gaussian"])
def test_a_long_stretch_inside_the_noise_takes_few_logarithms(
    mechanism: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import flux_stats.noise_merging as merging

    calls = []

    def counted(count: int) -> int:
        calls.append(count)
        return ceil_ln(count)

    monkeypatch.setattr(merging, "ceil_ln", counted)
    assert merged_runs([Fraction(0)] * 3000, mechanism, Fraction(10)) == ()
    assert len(calls) <= 3


@pytest.mark.parametrize("mechanism", ["laplace", "gaussian"])
def test_runs_found_by_the_cached_floors_match_the_floor_of_each_width(mechanism: str) -> None:
    rng = random.Random(20261202)
    scale = Fraction(10)
    for _ in range(40):
        values = [Fraction(rng.randint(-20, 30)) for _ in range(rng.randint(1, 60))]
        cells = len(values)
        single = noise_floor(mechanism, scale, cells)
        expected = []
        first, total, open_run = 0, Fraction(0), False
        for position, value in enumerate(values):
            if value > single:
                open_run = False
                continue
            if not open_run:
                first, total, open_run = position, Fraction(0), True
            total += value
            width = position - first + 1
            if width >= 2 and total > _reference_floor(mechanism, scale, cells, width):
                expected.append(Run(first=first, last=position, total=total))
                open_run = False
        assert merged_runs(values, mechanism, scale) == tuple(expected)
