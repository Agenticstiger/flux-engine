# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ceiling a run's privacy ledger is held to (ADR 0041 section 7), and the bundle's own.

The built-in ceiling is epsilon 10 at delta ``min(1/N^2, 1e-6)``, or ``1e-9`` when no release
publishes N. A Simulation may tighten it under ``privacy.maximumLoss`` and never loosen it
(``FLX-3105``). This module imports only the ledger's arithmetic and the error catalog, so the seam
can refuse a ceiling that loosens when it reads the bundle, without importing the evidence.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, Decimal
from typing import Any, Mapping, Optional

from flux_engine.core.errors import FluxError, get
from flux_engine.governance import ledger as L

__all__ = [
    "BUILT_IN_EPSILON",
    "Ceiling",
    "built_in_ceiling",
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
_DOWN = Context(prec=30, rounding=ROUND_FLOOR)
_SHOWN = Decimal("0.000001")


@dataclass(frozen=True)
class Ceiling:
    """The most a run's ledger may total and still meet a floor of ``P3`` or ``P4``."""

    epsilon: Decimal
    delta: Decimal
    source: str


def built_in_ceiling(units: Optional[int]) -> Ceiling:
    """Epsilon 10 at delta ``min(1/N^2, 1e-6)``, or at ``1e-9`` when *units* (N) is unknown."""
    if units is None:
        return Ceiling(BUILT_IN_EPSILON, _UNKNOWN_N_DELTA, "the built-in ceiling")
    if isinstance(units, bool) or not isinstance(units, int) or units < 1:
        raise ValueError("the number of units is a whole number of at least 1")
    inverse = _DOWN.divide(Decimal(1), Decimal(units) * Decimal(units))
    return Ceiling(BUILT_IN_EPSILON, min(inverse, _BUILT_IN_DELTA), "the built-in ceiling")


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
    if epsilon > built_in.epsilon:
        raise FluxError(
            code,
            f"{where}.epsilon is above {shown(built_in.epsilon)}, the built-in ceiling: a "
            "Simulation may tighten the ceiling and never loosen it",
        )
    if delta.is_zero() or delta > built_in.delta:
        raise FluxError(
            code,
            f"{where}.delta is zero or above {shown_delta(built_in.delta)}, the built-in "
            "ceiling's delta: a Simulation may tighten the ceiling and never loosen it",
        )
    return Ceiling(epsilon, delta, "the bundle's maximumLoss")


def shown(value: Decimal) -> str:
    # Wide enough for any total the ledger returns: a quantize past the context's digits fails.
    wide = Context(prec=max(28, value.adjusted() + 10))
    text = format(value.quantize(_SHOWN, rounding=ROUND_CEILING, context=wide), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def shown_delta(value: Decimal) -> str:
    return format(value, ".6g")
