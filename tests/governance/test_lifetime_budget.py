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
)

UNIT = L.Unit("member")
RELEASE = "sha256:" + "1" * 64
OTHER = "sha256:" + "2" * 64


def _total(*rhos: str, delta: str = "1e-9") -> L.Total:
    entries = [
        L.Entry(release, L.ZCDpEvent(Decimal(rho)), "full", UNIT)
        for release, rho in zip((RELEASE, OTHER)[: len(rhos)], rhos, strict=True)
    ]
    return L.compose(entries, delta, UNIT)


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


def test_epsilon_ten_still_bounds_a_delta_where_rho_one_converts_above_it() -> None:
    ceiling = read_maximum_loss({"epsilon": "10", "delta": "1e-10"}, units=None, where="x")
    assert lifetime_epsilon(Decimal("1e-10")) > Decimal(10)
    assert ceiling.epsilon == Decimal(10)


def test_a_maximum_loss_above_rho_one_at_its_delta_is_refused() -> None:
    with pytest.raises(FluxError) as caught:
        read_maximum_loss({"epsilon": "9.6", "delta": "1e-9"}, units=None, where="sim")
    assert caught.value.code.code == "FLX-3105"
    assert "rho 1" in caught.value.detail


def test_a_maximum_loss_within_rho_one_tightens() -> None:
    ceiling = read_maximum_loss({"epsilon": "9", "delta": "1e-10"}, units=None, where="sim")
    assert ceiling.epsilon == Decimal(9)
    assert ceiling.source == "the bundle's maximumLoss"


def test_releases_that_add_to_rho_one_are_within_the_budget() -> None:
    check_budget(_total("0.75", "0.25"), built_in_ceiling(None))


def test_releases_past_rho_one_are_refused_by_their_total_rho() -> None:
    with pytest.raises(FluxError) as caught:
        check_budget(_total("0.75", "0.2501"), built_in_ceiling(None))
    assert caught.value.code.code == "FLX-4010"
    assert "rho 1.0001" in caught.value.detail
    assert "rho 1," in caught.value.detail


def test_a_mixed_ledger_past_the_budget_is_refused_by_its_epsilon() -> None:
    entries = [
        L.Entry(RELEASE, L.ZCDpEvent(Decimal("0.9")), "full", UNIT),
        L.Entry(OTHER, L.LaplaceDpEvent(Decimal("1")), "full", UNIT),
    ]
    with pytest.raises(FluxError) as caught:
        check_budget(L.compose(entries, "1e-9", UNIT), built_in_ceiling(None))
    assert caught.value.code.code == "FLX-4010"
    assert "epsilon" in caught.value.detail


def test_a_tighter_bundle_budget_refuses_with_the_same_code() -> None:
    ceiling = read_maximum_loss({"epsilon": "1", "delta": "1e-9"}, units=None, where="sim")
    with pytest.raises(FluxError) as caught:
        check_budget(_total("0.5"), ceiling)
    assert caught.value.code.code == "FLX-4010"
    assert "the bundle's maximumLoss" in caught.value.detail


def test_a_partial_entry_adds_nothing_to_the_budget() -> None:
    entries = [
        L.Entry(RELEASE, L.ZCDpEvent(Decimal("0.5")), "full", UNIT),
        L.Entry(OTHER, L.ZCDpEvent(Decimal("4")), "partial", UNIT, leaves_out=("a count",)),
    ]
    check_budget(L.compose(entries, "1e-9", UNIT), built_in_ceiling(None))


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
