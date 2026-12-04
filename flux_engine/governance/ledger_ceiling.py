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

from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, Decimal
from functools import lru_cache
from typing import Any, List, Mapping, Optional, Sequence, Tuple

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
    "rho_bound",
    "spent_rho",
    "statement_entries",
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
BUILT_IN_SOURCE = "the built-in ceiling"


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
    return Ceiling(_most_epsilon(delta), delta, BUILT_IN_SOURCE)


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
    most = min(_most_epsilon(delta), built_in.epsilon)
    if epsilon > most:
        raise FluxError(
            code,
            f"{where}.epsilon is above {shown(most)}, the built-in ceiling (epsilon 10, or rho "
            f"{shown(LIFETIME_RHO)} where that is smaller, at delta {shown_delta(built_in.delta)} "
            "and at the bundle's own): a Simulation may tighten the ceiling and never loosen it, "
            "and a smaller delta buys no larger epsilon",
        )
    return Ceiling(epsilon, delta, "the bundle's maximumLoss")


#: Upward arithmetic for a rho bound, so a bound is never rounded below the loss it bounds.
_UP = Context(prec=40, rounding=ROUND_CEILING)
_DOWN_WIDE = Context(prec=40, rounding=ROUND_FLOOR)
#: What the ledger's 30-digit noise multipliers may add to an exact rho: an irrational multiplier
#: (a Gaussian of scale 1 at squared sensitivity 2) is kept rounded down, which raises its bound by
#: less than this. A total within it of the budget is within the budget.
_ARITHMETIC_SLACK = Decimal("1e-25")


def _inverse_square_half(value: Decimal) -> Decimal:
    """``1 / (2 value^2)``, rounded up."""
    return _UP.divide(
        Decimal(1), _DOWN_WIDE.multiply(Decimal(2), _DOWN_WIDE.multiply(value, value))
    )


def rho_bound(event: L.Event) -> Optional[Decimal]:
    """The rho of a zCDP bound on *event*, rounded up, or ``None`` when it has none.

    ``ZCDpEvent`` is its rho; a Gaussian of noise multiplier ``m`` is ``1/(2 m^2)``; a discrete
    Gaussian is ``D^2/(2 s^2)`` (Canonne, Kamath and Steinke 2020); a pure-DP release, a Laplace
    of multiplier ``m`` (epsilon ``1/m``) or ``EpsilonDeltaDpEvent`` with delta 0, is ``epsilon^2/2``
    (Bun and Steinke 2016, Proposition 1.4); a Poisson-subsampled Gaussian is bounded by its inner
    Gaussian, since subsampling never raises a Renyi divergence; compositions add. An approximate-DP
    event (delta above 0) has no such bound.
    """
    if isinstance(event, L.ZCDpEvent):
        return event.rho
    if isinstance(event, (L.GaussianDpEvent, L.LaplaceDpEvent)):
        return _inverse_square_half(event.noise_multiplier)
    if isinstance(event, L.DiscreteGaussianDpEvent):
        return _UP.multiply(
            _UP.multiply(event.sensitivity, event.sensitivity), _inverse_square_half(event.sigma)
        )
    if isinstance(event, L.EpsilonDeltaDpEvent):
        if not event.delta.is_zero():
            return None
        return _UP.divide(_UP.multiply(event.epsilon, event.epsilon), Decimal(2))
    if isinstance(event, L.PoissonSampledDpEvent):
        # Sampling a record with probability q never raises the Renyi divergence of the mechanism
        # it feeds (joint quasi-convexity), so the inner Gaussian's bound holds for the step.
        return rho_bound(event.event)
    if isinstance(event, L.SelfComposedDpEvent):
        inner = rho_bound(event.event)
        return None if inner is None else _UP.multiply(inner, Decimal(event.count))
    if isinstance(event, L.ComposedDpEvent):
        total = Decimal(0)
        for member in event.events:
            part = rho_bound(member)
            if part is None:
                return None
            total = _UP.add(total, part)
        return total
    return None


def _group(entry: L.Entry, unit: L.Unit) -> int:
    """The group an entry's unit is charged at: 1 at the ledger's unit, ``k`` at a finer one."""
    return 1 if entry.unit == unit else int(entry.group_size or 1)


def _budget_text(ceiling: Ceiling) -> str:
    return (
        f"the budget of these records is rho {shown(LIFETIME_RHO)}, for every release of them, "
        f"held as epsilon {shown(ceiling.epsilon)} at delta {shown_delta(ceiling.delta)} "
        f"({ceiling.source})"
    )


def spent_rho(
    entries: Sequence[L.Entry],
    unit: L.Unit,
    ceiling: Ceiling,
    stated: Optional[Mapping[str, L.Event]] = None,
) -> Decimal:
    """What a set of records' releases spend of the budget, in rho, rounded up.

    Every entry counts, a partial one too (its event bounds at least what it covers), ``k^2`` times
    at a finer unit of group ``k``. A release in *stated* counts by its stated loss's rho bound when
    that has one, and by its event's otherwise. An entry with no rho bound (an approximate-DP event at a
    delta above 0) cannot be held to the budget and is refused (``FLX-4010``): it fails closed.
    """
    spent = Decimal(0)
    for entry in entries:
        claimed = (stated or {}).get(entry.release)
        rho = rho_bound(claimed) if claimed is not None else None
        if rho is None:
            rho = rho_bound(entry.event)
        if rho is None:
            raise FluxError(
                FLX_4010,
                f"the release {entry.release[:24]}... states its loss as an event with no rho "
                f"bound (an approximate-DP event at a delta above 0), so it cannot be held to the "
                f"budget: {_budget_text(ceiling)}; state the release under zero-concentrated or "
                "pure DP, or its loss as the event of its rho bound",
            )
        group = _group(entry, unit)
        spent = _UP.add(spent, _UP.multiply(rho, Decimal(group * group)))
    return spent


def statement_entries(
    entries: Sequence[L.Entry],
    unit: L.Unit,
    delta: Decimal,
    stated: Optional[Mapping[str, L.Event]] = None,
) -> Tuple[List[L.Entry], L.Total]:
    """The entries a receipt and a privacy statement write, and their total at *delta*.

    A release in *stated* is entered with the event its stated loss defines (PRIVACY-STATEMENT-SPEC.md
    section 3.4). Where that cannot compose at *delta*, an approximate-DP loss whose own delta leaves
    nothing to convert the rest at, the release is entered with the event of its parts, which the
    stated loss bounds. The budget's epsilon check and the receipt read the same entries.
    """
    if stated:
        swapped = [
            replace(entry, event=stated[entry.release]) if entry.release in stated else entry
            for entry in entries
        ]
        try:
            return swapped, L.compose(swapped, delta, unit)
        except FluxError:
            pass
    return list(entries), L.compose(entries, delta, unit)


def check_budget(
    entries: Sequence[L.Entry],
    unit: L.Unit,
    ceiling: Ceiling,
    stated: Optional[Mapping[str, L.Event]] = None,
) -> Decimal:
    """Refuse (``FLX-4010``) a set of records whose releases spend past the lifetime budget.

    Read whatever floor the run must meet: the budget is the records', not the floor's. The spend
    is :func:`spent_rho`, and it may not pass rho 1. A ceiling a bundle tightens also holds the
    ledger, as it composes at the ceiling's delta, to its epsilon. The ledger refuses (its own code)
    an entry at a unit it cannot convert. Returns the spend.
    """
    spent = spent_rho(entries, unit, ceiling, stated)
    if spent > LIFETIME_RHO + _ARITHMETIC_SLACK:
        raise FluxError(
            FLX_4010,
            f"the releases of these records spend rho {shown(spent)}, past the budget: "
            f"{_budget_text(ceiling)}; release with a smaller budget, since no option raises it",
        )
    if ceiling.source == BUILT_IN_SOURCE:
        return spent
    _, total = statement_entries(entries, unit, ceiling.delta, stated)
    if total.epsilon > ceiling.epsilon:
        raise FluxError(
            FLX_4010,
            f"the run's ledger totals epsilon {shown(total.epsilon)} over its full-cover "
            f"releases, past the budget: {_budget_text(ceiling)}; release with a smaller budget, "
            "since no option raises it",
        )
    return spent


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
        if _UP.multiply(epsilon, epsilon) > 2 * LIFETIME_RHO:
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
