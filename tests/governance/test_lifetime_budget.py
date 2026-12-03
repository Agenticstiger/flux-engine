# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The lifetime budget: rho 1 for every release of one set of records, refused past it (``FLX-4010``).

The built-in ceiling is the smaller of epsilon 10 and the ledger's own conversion of rho 1 at the
ceiling's delta, so a ledger of zCDP releases is held to a total rho of 1 and a mixed ledger to the
same epsilon. A Simulation's ``privacy.maximumLoss`` may only tighten it (``FLX-3105``). A release
that states more than the budget is refused from its stated loss alone.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.governance import ledger as L
from flux_engine.governance.ledger_ceiling import (
    LIFETIME_RHO,
    built_in_ceiling,
    check_budget,
    check_stated_loss,
    lifetime_epsilon,
    read_maximum_loss,
    rho_bound,
)

UNIT = L.Unit("member")
RELEASE = "sha256:" + "1" * 64
OTHER = "sha256:" + "2" * 64


def _entries(*rhos: str) -> list:
    return [
        L.Entry(release, L.ZCDpEvent(Decimal(rho)), "full", UNIT)
        for release, rho in zip((RELEASE, OTHER)[: len(rhos)], rhos, strict=True)
    ]


def _total(*rhos: str, delta: str = "1e-9") -> L.Total:
    return L.compose(_entries(*rhos), delta, UNIT)


def _refused(entries: list, ceiling: object = None) -> str:
    with pytest.raises(FluxError) as caught:
        check_budget(entries, UNIT, ceiling or built_in_ceiling(None))
    assert caught.value.code.code == "FLX-4010"
    return caught.value.detail


def test_the_lifetime_budget_is_rho_one() -> None:
    assert LIFETIME_RHO == Decimal(1)


@pytest.mark.parametrize("delta", ["1e-6", "1e-9", "1e-10"])
def test_the_lifetime_epsilon_is_the_ledgers_conversion_of_rho_one(delta: str) -> None:
    assert lifetime_epsilon(Decimal(delta)) == _total("1", delta=delta).epsilon


def test_the_built_in_ceiling_is_rho_one_where_that_is_below_epsilon_ten() -> None:
    unknown = built_in_ceiling(None)
    assert unknown.delta == Decimal("1e-9")
    assert unknown.epsilon == lifetime_epsilon(Decimal("1e-9"))
    assert Decimal("9.5") < unknown.epsilon < Decimal("9.53")
    assert built_in_ceiling(10).epsilon == lifetime_epsilon(Decimal("1e-6"))


def test_a_smaller_delta_buys_no_larger_epsilon() -> None:
    # rho 1 converts above epsilon 10 at 1e-10, yet the ceiling stays the built-in one's epsilon.
    assert lifetime_epsilon(Decimal("1e-10")) > Decimal(10)
    with pytest.raises(FluxError) as caught:
        read_maximum_loss({"epsilon": "10", "delta": "1e-10"}, units=None, where="sim")
    assert caught.value.code.code == "FLX-3105"


def test_a_maximum_loss_above_rho_one_at_its_delta_is_refused() -> None:
    with pytest.raises(FluxError) as caught:
        read_maximum_loss({"epsilon": "9.6", "delta": "1e-9"}, units=None, where="sim")
    assert caught.value.code.code == "FLX-3105"
    assert "rho 1" in caught.value.detail


def test_a_maximum_loss_within_rho_one_tightens() -> None:
    ceiling = read_maximum_loss({"epsilon": "9", "delta": "1e-10"}, units=None, where="sim")
    assert ceiling.epsilon == Decimal(9)
    assert ceiling.source == "the bundle's maximumLoss"


# -- every release's loss is held in rho where it has a rho bound -------------------------------

GAUSS = L.GaussianDpEvent(Decimal(2))


@pytest.mark.parametrize(
    "event, rho",
    [
        (L.ZCDpEvent(Decimal("0.3")), "0.3"),
        (GAUSS, "0.125"),  # 1 / (2 m^2)
        (L.DiscreteGaussianDpEvent(Decimal(2), Decimal(1)), "0.125"),  # D^2 / (2 s^2)
        (L.LaplaceDpEvent(Decimal(2)), "0.125"),  # epsilon 1/m, pure DP, epsilon^2 / 2
        (L.EpsilonDeltaDpEvent(Decimal(1), Decimal(0)), "0.5"),
        (L.SelfComposedDpEvent(GAUSS, 3), "0.375"),
        # subsampling never raises a Renyi divergence: the inner Gaussian bounds the step
        (L.PoissonSampledDpEvent(Decimal("0.01"), GAUSS), "0.125"),
        (L.ComposedDpEvent((GAUSS, L.ZCDpEvent(Decimal("0.5")))), "0.625"),
    ],
    ids=lambda value: type(value).__name__ if not isinstance(value, str) else value,
)
def test_an_event_has_the_rho_bound_of_its_mechanism(event: L.Event, rho: str) -> None:
    assert rho_bound(event) == Decimal(rho)


@pytest.mark.parametrize(
    "event",
    [
        L.EpsilonDeltaDpEvent(Decimal("0.1"), Decimal("0.000000001")),
        L.ComposedDpEvent((GAUSS, L.EpsilonDeltaDpEvent(Decimal("1"), Decimal("1e-9")))),
    ],
    ids=lambda value: type(value).__name__,
)
def test_an_approximate_dp_event_has_no_rho_bound(event: L.Event) -> None:
    assert rho_bound(event) is None


def test_releases_that_add_to_rho_one_are_within_the_budget() -> None:
    check_budget(_entries("0.75", "0.25"), UNIT, built_in_ceiling(None))


def test_releases_past_rho_one_are_refused_by_their_total_rho() -> None:
    detail = _refused(_entries("0.75", "0.2501"))
    assert "rho 1.0001" in detail
    assert "rho 1," in detail


def test_a_laplace_release_is_held_in_rho_not_at_the_ceilings_delta() -> None:
    # epsilon 9.5 at delta 0 is rho 45.125, whatever epsilon it converts to at 1e-9.
    laplace = L.Entry(RELEASE, L.LaplaceDpEvent(Decimal(1) / Decimal("9.5")), "full", UNIT)
    assert "rho 45.1" in _refused([laplace])


def test_a_pure_dp_release_stated_as_epsilon_and_delta_zero_is_held_in_rho() -> None:
    pure = L.Entry(RELEASE, L.EpsilonDeltaDpEvent(Decimal(5), Decimal(0)), "full", UNIT)
    assert "rho 12.5" in _refused([pure])


def test_a_partial_entry_counts_toward_the_budget() -> None:
    entries = [
        L.Entry(RELEASE, L.ZCDpEvent(Decimal("0.2")), "full", UNIT),
        L.Entry(OTHER, L.ZCDpEvent(Decimal("0.9")), "partial", UNIT, leaves_out=("a count",)),
    ]
    assert "rho 1.1" in _refused(entries)


def test_an_entry_at_a_finer_unit_counts_its_group() -> None:
    finer = L.Entry(RELEASE, L.ZCDpEvent(Decimal("0.2")), "full", L.Unit("member"), group_size=3)
    coarse = L.Unit("member", ("visit",))
    with pytest.raises(FluxError) as caught:
        check_budget([finer], coarse, built_in_ceiling(None))
    assert "rho 1.8" in caught.value.detail


def test_a_gaussian_at_exactly_rho_one_is_within_the_budget() -> None:
    # scale 1, squared sensitivity 2: the multiplier 1/sqrt 2 is kept to the ledger's 30 digits.
    multiplier = Decimal(1) / Decimal(2).sqrt()
    entry = L.Entry(RELEASE, L.GaussianDpEvent(multiplier), "full", UNIT)
    check_budget([entry], UNIT, built_in_ceiling(None))


@pytest.mark.parametrize(
    "event",
    [
        # (9.5, 1e-12) converts under epsilon 9.52 at 1e-9, yet it has no rho: refused, not passed.
        L.EpsilonDeltaDpEvent(Decimal("9.5"), Decimal("0.000000000001")),
        L.SelfComposedDpEvent(L.EpsilonDeltaDpEvent(Decimal("1"), Decimal("1e-10")), 2),
    ],
    ids=lambda value: type(value).__name__,
)
def test_a_release_with_no_rho_bound_is_refused(event: L.Event) -> None:
    entries = [L.Entry(OTHER, event, "full", UNIT)]
    assert "no rho bound" in _refused(entries)


def test_a_tighter_bundle_budget_refuses_with_the_same_code() -> None:
    ceiling = read_maximum_loss({"epsilon": "1", "delta": "1e-9"}, units=None, where="sim")
    assert "the bundle's maximumLoss" in _refused(_entries("0.5"), ceiling)


@pytest.mark.parametrize(
    "loss",
    [
        {"rho": "1"},
        {"rho": "0.25"},
        {"epsilon": "1.4", "delta": "0"},
        {"epsilon": "9.5", "delta": "1e-9"},
    ],
)
def test_a_release_stating_at_most_the_budget_is_read(loss: dict) -> None:
    check_stated_loss(loss, where="the pinned profile")


@pytest.mark.parametrize(
    ("loss", "shown"),
    [
        ({"rho": "1.0000001"}, "rho"),
        ({"rho": "5"}, "rho"),
        ({"epsilon": "1.5", "delta": "0"}, "epsilon"),
        # epsilon^2 just above 2: the square is not rounded down into the budget
        ({"epsilon": "1.4142135623730950488016887242097", "delta": "0"}, "epsilon"),
        ({"epsilon": "9.6", "delta": "1e-9"}, "epsilon"),
        ({"epsilon": "1", "delta": "0.001"}, "delta"),
    ],
)
def test_a_release_stating_more_than_the_budget_is_refused(loss: dict, shown: str) -> None:
    with pytest.raises(FluxError) as caught:
        check_stated_loss(loss, where="the pinned profile")
    assert caught.value.code.code == "FLX-4010"
    assert caught.value.detail.startswith("the pinned profile")
    assert shown in caught.value.detail
