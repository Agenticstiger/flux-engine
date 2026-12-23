# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The divergences an entry is held to, and the pull-back of a transition row (ADR 0043 section 6).

Every number here is a ``decimal`` in one pinned context (28 digits, ``ROUND_HALF_EVEN``), and every
sum runs in a fixed order, so any machine gives the same row and the same verdict for the same
entry. The tests pin the results as vectors.

* :func:`multiplier_divergence` is ``m ln m - m + 1``, the divergence of a Poisson process whose
  rate is multiplied by ``m``, per unit of its rate and exposure. A multiplier is held in thousandths.
* :func:`row_divergence` is ``KL(q || p)`` in nats for a transition row ``q`` against the bundle's
  row ``p``. A row is held as integer weights in millionths that total 1,000,000.
* :func:`pull_back` returns a row whose divergence from the bundle's is within a cap. It walks the
  exponential tilt path ``q_t`` proportional to ``p^(1-t) q^t``, whose divergence from ``p`` grows
  with ``t``: a fixed 20-step bisection finds the largest ``t`` within the cap, the row is floored at
  one grid step per allowed state, rounded by largest remainder with ties broken by the state's name
  in NFC, and checked again. A row still over the cap tries the bisection's next lower value, and
  when none fits the result is the bundle's row exactly (``None``).

Adapted, not copied: the tilt path is the one a KL-constrained projection onto a probability simplex
follows (the exponential family through ``p`` and ``q``), and the divergence of a rate multiplier is
the Poisson relative entropy.
"""

from __future__ import annotations

import decimal
from decimal import ROUND_HALF_EVEN, Decimal
from fractions import Fraction
from typing import Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from flux_engine.core.canonical import nfc

__all__ = [
    "BISECTION_STEPS",
    "CONTEXT",
    "GRID",
    "THOUSANDTHS",
    "decimal_of",
    "multiplier_divergence",
    "pull_back",
    "row_divergence",
    "states_in_order",
]

#: The grid a transition row is held on: weights in millionths totalling this.
GRID = 1_000_000
#: A multiplier is an integer in thousandths.
THOUSANDTHS = 1_000
#: The fixed number of halvings the pull-back makes.
BISECTION_STEPS = 20

#: The pinned context of every divergence: 28 digits, half-even, the default traps.
CONTEXT = decimal.Context(
    prec=28,
    rounding=ROUND_HALF_EVEN,
    Emin=-999_999,
    Emax=999_999,
    capitals=1,
    clamp=0,
    flags=[],
    traps=[decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow],
)

_ZERO = Decimal(0)
_ONE = Decimal(1)
_TWO = Decimal(2)


def decimal_of(value: Fraction) -> Decimal:
    """*value* as a decimal in the pinned context (its numerator over its denominator, rounded once)."""
    return CONTEXT.divide(Decimal(value.numerator), Decimal(value.denominator))


def states_in_order(states: Sequence[str]) -> List[str]:
    """*states* in the canonical order every sum runs in: by NFC name, then by the name as written."""
    return sorted(states, key=lambda name: (nfc(name), name))


def multiplier_divergence(thousandths: int) -> Decimal:
    """``m ln m - m + 1`` for the multiplier ``thousandths / 1000``; 1 for a multiplier of 0 (its limit)."""
    if isinstance(thousandths, bool) or not isinstance(thousandths, int) or thousandths < 0:
        raise ValueError(
            f"a multiplier is a whole number of thousandths, 0 or more: {thousandths!r}"
        )
    if thousandths == 0:
        return _ONE
    multiplier = CONTEXT.divide(Decimal(thousandths), Decimal(THOUSANDTHS))
    return CONTEXT.add(
        CONTEXT.subtract(CONTEXT.multiply(multiplier, CONTEXT.ln(multiplier)), multiplier), _ONE
    )


def _shares(row: Mapping[str, int]) -> Dict[str, Decimal]:
    """A row's weights in millionths as shares, each rounded once in the pinned context."""
    return {name: CONTEXT.divide(Decimal(weight), Decimal(GRID)) for name, weight in row.items()}


def _kl(q: Mapping[str, Decimal], p: Mapping[str, Decimal]) -> Decimal:
    """``sum q ln(q / p)`` over the states in canonical order; a state with no share adds nothing."""
    total = _ZERO
    for name in states_in_order(list(q)):
        share = q[name]
        if share == 0:
            continue
        base = p.get(name, _ZERO)
        if base == 0:
            raise ValueError(f"a row gives weight to {name!r}, which the bundle's row forbids")
        total = CONTEXT.add(total, CONTEXT.multiply(share, CONTEXT.ln(CONTEXT.divide(share, base))))
    return total


def row_divergence(row: Mapping[str, int], bundle: Mapping[str, Fraction]) -> Decimal:
    """``KL(q || p)`` in nats: *row* in millionths against *bundle*, the bundle's row as exact shares.

    *bundle* holds each allowed state's weight, which is read against their total, so the weights
    need not total one. A state the bundle forbids (weight 0) and the row weights is a ``ValueError``.
    """
    return _kl(_shares(row), _bundle_shares(bundle))


def _bundle_shares(bundle: Mapping[str, Fraction]) -> Dict[str, Decimal]:
    total = sum((weight for weight in bundle.values()), Fraction(0))
    if total <= 0:
        raise ValueError("the bundle's row totals zero")
    return {name: decimal_of(weight / total) for name, weight in bundle.items() if weight > 0}


def _tilt(p: Mapping[str, Decimal], q: Mapping[str, Decimal], t: Decimal) -> Dict[str, Decimal]:
    """The row ``p^(1-t) q^t`` normalised, over the states of *p*, summed in canonical order."""
    raw: Dict[str, Decimal] = {}
    for name in states_in_order(list(p)):
        share = q.get(name, _ZERO)
        if share == 0:
            raw[name] = _ZERO
            continue
        exponent = CONTEXT.add(
            CONTEXT.multiply(CONTEXT.subtract(_ONE, t), CONTEXT.ln(p[name])),
            CONTEXT.multiply(t, CONTEXT.ln(share)),
        )
        raw[name] = CONTEXT.exp(exponent)
    total = _ZERO
    for name in states_in_order(list(raw)):
        total = CONTEXT.add(total, raw[name])
    return {name: CONTEXT.divide(value, total) for name, value in raw.items()}


def _to_grid(shares: Mapping[str, Decimal], allowed: Sequence[str]) -> Dict[str, int]:
    """*shares* on the grid: at least one step for each allowed state, totalling :data:`GRID`.

    Each share is floored to whole steps and raised to one; the shortfall goes one step each to the
    largest remainders and an excess is taken one step each from the smallest remainders among the
    states above one step, ties broken by the state's name in NFC.
    """
    order = states_in_order(list(allowed))
    scaled = {name: CONTEXT.multiply(shares.get(name, _ZERO), Decimal(GRID)) for name in order}
    steps = {
        name: max(1, int(scaled[name].to_integral_value(rounding=decimal.ROUND_FLOOR)))
        for name in order
    }
    remainder = {name: CONTEXT.subtract(scaled[name], Decimal(steps[name])) for name in order}
    gap = GRID - sum(steps.values())
    if gap > 0:
        ranked = sorted(order, key=lambda name: (-remainder[name], nfc(name), name))
        for index in range(gap):
            steps[ranked[index % len(ranked)]] += 1
    elif gap < 0:
        ranked = sorted(
            (name for name in order if steps[name] > 1),
            key=lambda name: (remainder[name], nfc(name), name),
        )
        for index in range(-gap):
            steps[ranked[index % len(ranked)]] -= 1
    return steps


def is_bundles_row(row: Mapping[str, int], bundle: Mapping[str, Fraction]) -> bool:
    """Whether *row*, in millionths, is *bundle*'s own row in whole weights.

    Each weight is its share rounded up or down. A state whose share is under a step still takes a
    whole one, so one state of the largest share may give up a step for each of those. A row can
    lack such weights only when those states number in the thousands and outweigh the largest.
    """
    total = sum(bundle.values(), Fraction(0))
    steps = {name: weight / total * GRID for name, weight in bundle.items() if weight > 0}
    off = [name for name, share in steps.items() if abs(row.get(name, 0) - share) >= 1]
    if len(off) != 1:
        return not off
    given = steps[off[0]] - row.get(off[0], 0)
    raised = sum(share < 1 for share in steps.values())
    return steps[off[0]] == max(steps.values()) and 0 < given < 1 + raised


def _lowers(history: Sequence[Decimal]) -> Iterator[Decimal]:
    """The values the bisection's lower end took, the largest first."""
    return iter(sorted(set(history), reverse=True))


def pull_back(
    row: Mapping[str, int], bundle: Mapping[str, Fraction], cap: Decimal
) -> Tuple[Optional[Dict[str, int]], Decimal]:
    """*row* held within *cap* nats of *bundle*: ``(row, its divergence)``.

    *row* is returned unchanged when it is within the cap. Otherwise the result is the tilt
    towards the bundle described in the module text, and ``None`` for the row, with divergence 0,
    when no value of ``t`` fits: the bundle's own row, which is no entry at all.
    """
    if cap < 0:
        raise ValueError("a cap is 0 nats or more")
    p = _bundle_shares(bundle)
    q = _shares(row)
    held = _kl(q, p)
    if held <= cap:
        return dict(row), held
    lower = _ZERO
    upper = _ONE
    history: List[Decimal] = []
    for _ in range(BISECTION_STEPS):
        middle = CONTEXT.divide(CONTEXT.add(lower, upper), _TWO)
        if _kl(_tilt(p, q, middle), p) <= cap:
            lower = middle
            history.append(lower)
        else:
            upper = middle
    allowed = list(p)
    for t in _lowers(history):
        candidate = _to_grid(_tilt(p, q, t), allowed)
        divergence = _kl(_shares(candidate), p)
        if divergence <= cap:
            return candidate, divergence
    return None, _ZERO
