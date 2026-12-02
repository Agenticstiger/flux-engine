# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ceiling a run's privacy ledger is held to (ADR 0041 section 7), and the bundle's own.

Every release of one set of records shares one lifetime budget, rho 1. The built-in ceiling is the
smaller of epsilon 10 and the ledger's own conversion of rho 1, at delta ``min(1/N^2, 1e-6)``, or
``1e-9`` when no release publishes N. A Simulation may tighten it under ``privacy.maximumLoss`` and
never loosen it (``FLX-3105``). A ledger past its ceiling is refused (``FLX-4010``), whatever floor
the run must meet, and so is a release that states more than the budget. The bound is fixed once
and never raised, after OpenDP's privacy filter (MIT) and diffprivlib's ``BudgetAccountant`` (MIT).
This module imports only the ledger's arithmetic and the error catalog, so the seam can refuse a
ceiling that loosens when it reads the bundle, without importing the evidence.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, Decimal
from functools import lru_cache
from typing import Any, Mapping, Optional

from flux_engine.core.errors import FluxError, get
from flux_engine.governance import ledger as L
from flux_engine.governance.ledger_errors import FLX_4010

__all__ = [
    "BUILT_IN_EPSILON",
    "LIFETIME_RHO",
    "Ceiling",
    "built_in_ceiling",
    "check_budget",
    "check_stated_loss",
    "lifetime_epsilon",
    "read_maximum_loss",
    "shown",
    "shown_delta",
]

#: The built-in ceiling's epsilon (ADR 0041 section 7).
BUILT_IN_EPSILON = Decimal(10)
#: The built-in ceiling's delta when a release publishes N is at most this, and at most ``1/N^2``.
_BUILT_IN_DELTA = Decimal("1e-6")
#: The built-in ceiling's delta when no release publishes N.
_UNKNOWN_N_DELTA = Decimal("1e-9")
#: The lifetime budget of one set of records, in zero-concentrated DP. Nothing raises it.
LIFETIME_RHO = Decimal(1)
_UNIT = L.Unit("unit")
_NO_RELEASE = "sha256:" + "0" * 64
_DOWN = Context(prec=30, rounding=ROUND_FLOOR)
_SHOWN = Decimal("0.000001")


@dataclass(frozen=True)
class Ceiling:
    """The most a run's ledger may total and still meet a floor of ``P3`` or ``P4``."""

    epsilon: Decimal
    delta: Decimal
    source: str


@lru_cache(maxsize=64)
def lifetime_epsilon(delta: Decimal) -> Decimal:
    """The ledger's conversion of rho 1 at *delta*: the most a ledger of zCDP releases may total."""
    entry = L.Entry(_NO_RELEASE, L.ZCDpEvent(LIFETIME_RHO), "full", _UNIT)
    return L.compose([entry], delta, _UNIT).epsilon


def _most_epsilon(delta: Decimal) -> Decimal:
    return min(BUILT_IN_EPSILON, lifetime_epsilon(delta))


def built_in_ceiling(units: Optional[int]) -> Ceiling:
    """The smaller of epsilon 10 and rho 1, at delta ``min(1/N^2, 1e-6)``, or at ``1e-9`` when
    *units* (N) is unknown."""
    if units is None:
        delta = _UNKNOWN_N_DELTA
    elif isinstance(units, bool) or not isinstance(units, int) or units < 1:
        raise ValueError("the number of units is a whole number of at least 1")
    else:
        inverse = _DOWN.divide(Decimal(1), Decimal(units) * Decimal(units))
        delta = min(inverse, _BUILT_IN_DELTA)
    return Ceiling(_most_epsilon(delta), delta, "the built-in ceiling")


def _decimal(value: Any, where: str) -> Decimal:
    try:
        return L._number(value, where)  # the ledger's own reader of a decimal string
    except FluxError as error:
        raise FluxError(get("FLX-3105"), error.detail) from None


def read_maximum_loss(block: Any, *, units: Optional[int], where: str) -> Ceiling:
    """The ceiling a bundle declares under ``privacy.maximumLoss``, or the built-in one.

    The block is ``{epsilon, delta}``, each a decimal string, and nothing else. It may only tighten
    the built-in ceiling: an epsilon above 10, a delta above the built-in delta, a delta of zero or
    a malformed block is refused (``FLX-3105``). The ledger converts at the smaller delta, so a
    bundle cannot buy a smaller epsilon with a larger delta.
    """
    built_in = built_in_ceiling(units)
    if block is None:
        return built_in
    code = get("FLX-3105")
    if not isinstance(block, Mapping) or sorted(str(key) for key in block) != ["delta", "epsilon"]:
        raise FluxError(code, f"{where} is a mapping holding exactly epsilon and delta")
    epsilon = _decimal(block["epsilon"], f"{where}.epsilon")
    delta = _decimal(block["delta"], f"{where}.delta")
    if delta.is_zero() or delta > built_in.delta:
        raise FluxError(
            code,
            f"{where}.delta is zero or above {shown_delta(built_in.delta)}, the built-in "
            "ceiling's delta: a Simulation may tighten the ceiling and never loosen it",
        )
    most = _most_epsilon(delta)
    if epsilon > most:
        raise FluxError(
            code,
            f"{where}.epsilon is above {shown(most)}, the built-in ceiling at delta "
            f"{shown_delta(delta)} (epsilon 10, or rho {shown(LIFETIME_RHO)} where that is "
            "smaller): a Simulation may tighten the ceiling and never loosen it",
        )
    return Ceiling(epsilon, delta, "the bundle's maximumLoss")


def _zcdp_rho(event: L.Event) -> Optional[Decimal]:
    """The exact rho of an event made only of ``ZCDpEvent`` leaves, or ``None``."""
    if isinstance(event, L.ZCDpEvent):
        return event.rho
    if isinstance(event, L.SelfComposedDpEvent):
        inner = _zcdp_rho(event.event)
        return None if inner is None else inner * event.count
    if isinstance(event, L.ComposedDpEvent):
        return _sum_rho(event.events)
    return None


def _sum_rho(events: Any) -> Optional[Decimal]:
    total = Decimal(0)
    for member in events:
        part = _zcdp_rho(member)
        if part is None:
            return None
        total += part
    return total


def _total_rho(total: L.Total) -> Optional[Decimal]:
    if not total.applied:
        return None
    return _sum_rho([item.converted or item.event for item in total.applied])


def check_budget(total: L.Total, ceiling: Ceiling) -> None:
    """Refuse (``FLX-4010``) a ledger whose full-cover total is past *ceiling*.

    Read whatever floor the run must meet: the budget is the records', not the floor's. A ledger of
    zCDP releases is named by its total rho, any other by its epsilon. A partial entry adds nothing
    to the total, as the ledger composes it; the floor gate refuses it where a floor needs it.
    """
    budget = (
        f"the budget of these records is rho {shown(LIFETIME_RHO)}, for every release of them, "
        f"held as epsilon {shown(ceiling.epsilon)} at delta {shown_delta(ceiling.delta)} "
        f"({ceiling.source})"
    )
    if total.delta > ceiling.delta:
        raise FluxError(
            FLX_4010,
            f"the run's ledger is converted at delta {shown_delta(total.delta)}, above "
            f"{shown_delta(ceiling.delta)}; {budget}",
        )
    if total.epsilon <= ceiling.epsilon:
        return
    rho = _total_rho(total)
    spent = f"rho {shown(rho)}" if rho is not None else f"epsilon {shown(total.epsilon)}"
    raise FluxError(
        FLX_4010,
        f"the run's ledger totals {spent} over its full-cover releases, past the budget: "
        f"{budget}; release with a smaller budget, since no option raises it",
    )


def _stated_number(loss: Mapping[str, Any], key: str, where: str) -> Decimal:
    try:
        return L._number(loss[key], f"{where}.{key}")
    except FluxError as error:
        raise FluxError(FLX_4010, error.detail) from None


def check_stated_loss(loss: Any, *, where: str) -> None:
    """Refuse (``FLX-4010``) a release whose stated loss alone is past the lifetime budget.

    *loss* is a profile's ``privacyLoss``: ``{rho}`` under zero-concentrated DP, ``{epsilon, delta}``
    under approximate DP. A rho above 1 is refused; so is a pure-DP epsilon above ``sqrt 2``, which is
    rho 1 (an epsilon-DP release is ``epsilon^2 / 2``-zCDP), and an approximate-DP epsilon above the
    built-in ceiling at its own delta, or a delta above ``1e-6``. A loss of another shape is left to
    the profile's reader.
    """
    if not isinstance(loss, Mapping):
        return
    keys = sorted(str(key) for key in loss)
    budget = f"the budget of the records is rho {shown(LIFETIME_RHO)}, and no option raises it"
    if keys == ["rho"]:
        rho = _stated_number(loss, "rho", where)
        if rho > LIFETIME_RHO:
            raise FluxError(FLX_4010, f"{where} states rho {shown(rho)}; {budget}")
        return
    if keys != ["delta", "epsilon"]:
        return
    epsilon = _stated_number(loss, "epsilon", where)
    delta = _stated_number(loss, "delta", where)
    if delta.is_zero():
        if epsilon * epsilon > 2 * LIFETIME_RHO:
            raise FluxError(
                FLX_4010,
                f"{where} states epsilon {shown(epsilon)} at delta 0, which is more than "
                f"rho {shown(LIFETIME_RHO)}; {budget}",
            )
        return
    if delta > _BUILT_IN_DELTA:
        raise FluxError(
            FLX_4010,
            f"{where} states delta {shown_delta(delta)}, above {shown_delta(_BUILT_IN_DELTA)}; "
            f"{budget}",
        )
    most = _most_epsilon(delta)
    if epsilon > most:
        raise FluxError(
            FLX_4010,
            f"{where} states epsilon {shown(epsilon)} at delta {shown_delta(delta)}, above "
            f"{shown(most)}, the most rho {shown(LIFETIME_RHO)} allows there; {budget}",
        )


def shown(value: Decimal) -> str:
    # Wide enough for any total the ledger returns: a quantize past the context's digits fails.
    wide = Context(prec=max(28, value.adjusted() + 10))
    text = format(value.quantize(_SHOWN, rounding=ROUND_CEILING, context=wide), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def shown_delta(value: Decimal) -> str:
    return format(value, ".6g")
