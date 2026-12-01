# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The computation behind the privacy ledger (ADR 0041): events, Renyi DP curves, one conversion.

A ledger belongs to one set of records and one unit of privacy. Each entry states one release's
loss as an event in the vocabulary of dp-accounting 0.7.0 (Apache-2.0), with numbers written as
decimal strings. The engine turns every full-cover event into a Renyi DP curve at 156 pinned orders
with its own arithmetic, adds the curves order by order (Mironov 2017, Proposition 1) and converts
the sum once, at a delta, with the improved bound of Canonne, Kamath and Steinke 2020 (their
Proposition 12, in the form of equation 13). Entries that are an ``EpsilonDeltaDpEvent`` add to
that result by basic composition, and entries that cover only part of a release are returned apart
and never add.

**The arithmetic.** Everything runs in :mod:`decimal` at 60 digits with one module-level context
(``_CTX``) that rounds every inexact result up, never the thread's context. The logarithm, the
exponential and the square root round half to even whatever a context says, so each result is moved
to the next representable number above (an upper bound) or below (a lower bound), as
``flux_stats.noise`` does. A value that has to be an upper bound is built only from operations that
keep it one: a subtrahend or a divisor enters as a lower bound. Every curve value is an upper bound
of the true Renyi divergence, and the conversion rounds so that the epsilon it prints is never
below the bound. A decimal operation that overflows or is invalid is refused (``FLX-4006``).

**What stays outside.** The module reads no file, calls no function of the engine and nothing in the
engine calls it yet. The ledger's version, ``flux-ledger/1``, covers the orders, the curves and the
conversion written here.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import (
    ROUND_CEILING,
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
)
from functools import lru_cache
from typing import Any, Optional, Union

from flux_engine.core.errors import FluxError
from flux_engine.governance.ledger_errors import FLX_4006, FLX_4007, FLX_4008, FLX_4009

__all__ = [
    "ORDERS",
    "LEDGER_VERSION",
    "Applied",
    "ComposedDpEvent",
    "DiscreteGaussianDpEvent",
    "Entry",
    "EpsilonDeltaDpEvent",
    "Event",
    "GaussianDpEvent",
    "LaplaceDpEvent",
    "PartialEntry",
    "PoissonSampledDpEvent",
    "SelfComposedDpEvent",
    "Stated",
    "Total",
    "Unit",
    "ZCDpEvent",
    "check_stated",
    "check_stated_total",
    "compose",
    "epsilon_at",
    "parse_event",
    "rdp_curve",
]

LEDGER_VERSION = "flux-ledger/1"

#: dp-accounting 0.7.0, ``dp_accounting/rdp/rdp_privacy_accountant.py`` ``DEFAULT_RDP_ORDERS``
#: (commit 32f113c7): 1.1 to 10.9 in steps of 0.1, 11 to 63, then 128, 256, 512 and 1024. Written out
#: here so a later default of the library moves nothing; ``tests/vectors/privacy-ledger-vectors.json``
#: holds the same list and a test asserts the two are equal.
_ORDER_TEXT: tuple[str, ...] = (
    "1.1",
    "1.2",
    "1.3",
    "1.4",
    "1.5",
    "1.6",
    "1.7",
    "1.8",
    "1.9",
    "2",
    "2.1",
    "2.2",
    "2.3",
    "2.4",
    "2.5",
    "2.6",
    "2.7",
    "2.8",
    "2.9",
    "3",
    "3.1",
    "3.2",
    "3.3",
    "3.4",
    "3.5",
    "3.6",
    "3.7",
    "3.8",
    "3.9",
    "4",
    "4.1",
    "4.2",
    "4.3",
    "4.4",
    "4.5",
    "4.6",
    "4.7",
    "4.8",
    "4.9",
    "5",
    "5.1",
    "5.2",
    "5.3",
    "5.4",
    "5.5",
    "5.6",
    "5.7",
    "5.8",
    "5.9",
    "6",
    "6.1",
    "6.2",
    "6.3",
    "6.4",
    "6.5",
    "6.6",
    "6.7",
    "6.8",
    "6.9",
    "7",
    "7.1",
    "7.2",
    "7.3",
    "7.4",
    "7.5",
    "7.6",
    "7.7",
    "7.8",
    "7.9",
    "8",
    "8.1",
    "8.2",
    "8.3",
    "8.4",
    "8.5",
    "8.6",
    "8.7",
    "8.8",
    "8.9",
    "9",
    "9.1",
    "9.2",
    "9.3",
    "9.4",
    "9.5",
    "9.6",
    "9.7",
    "9.8",
    "9.9",
    "10",
    "10.1",
    "10.2",
    "10.3",
    "10.4",
    "10.5",
    "10.6",
    "10.7",
    "10.8",
    "10.9",
    "11",
    "12",
    "13",
    "14",
    "15",
    "16",
    "17",
    "18",
    "19",
    "20",
    "21",
    "22",
    "23",
    "24",
    "25",
    "26",
    "27",
    "28",
    "29",
    "30",
    "31",
    "32",
    "33",
    "34",
    "35",
    "36",
    "37",
    "38",
    "39",
    "40",
    "41",
    "42",
    "43",
    "44",
    "45",
    "46",
    "47",
    "48",
    "49",
    "50",
    "51",
    "52",
    "53",
    "54",
    "55",
    "56",
    "57",
    "58",
    "59",
    "60",
    "61",
    "62",
    "63",
    "128",
    "256",
    "512",
    "1024",
)

ORDERS: tuple[Decimal, ...] = tuple(Decimal(text) for text in _ORDER_TEXT)

#: The bounds of ADR 0041 section 8, checked before any arithmetic.
MAX_EVENTS = 65_536
MAX_DEPTH = 8
_MAX_TEXT = 64

#: The arithmetic that turns an event into a curve and a curve into an epsilon: 60 significant
#: digits and every inexact result rounded up. Written out here, not taken from the thread's
#: context, so no setting of the caller can move it.
_CTX = Context(
    prec=60,
    rounding=ROUND_CEILING,
    Emin=-999_999_999,
    Emax=999_999_999,
    traps=[InvalidOperation, Overflow, DivisionByZero],
)

#: Reads a number from a document: exact, because a text holds at most 64 characters.
_PARSE = Context(
    prec=100,
    rounding=ROUND_CEILING,
    Emin=-999_999_999,
    Emax=999_999_999,
    traps=[InvalidOperation, Overflow, DivisionByZero],
)

_ZERO = Decimal(0)
_ONE = Decimal(1)
_TWO = Decimal(2)
_HALF = Decimal("0.5")
_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,9})?")
_COUNT = re.compile(r"[1-9][0-9]*")
_INFINITY = Decimal("Infinity")


# ----------------------------------------------------------------------------------------------
# Directed arithmetic. ``_up`` operations return a value at or above the exact result, ``_dn`` ones
# at or below it. Negation is ``copy_negate`` (exact); the unary minus of a Decimal rounds in the
# thread's context.
# ----------------------------------------------------------------------------------------------


def _neg(x: Decimal) -> Decimal:
    return x.copy_negate()


def _add_up(a: Decimal, b: Decimal) -> Decimal:
    return _CTX.add(a, b)


def _add_dn(a: Decimal, b: Decimal) -> Decimal:
    return _neg(_CTX.add(_neg(a), _neg(b)))


def _sub_up(a: Decimal, b: Decimal) -> Decimal:
    return _CTX.subtract(a, b)


def _sub_dn(a: Decimal, b: Decimal) -> Decimal:
    return _neg(_CTX.subtract(b, a))


def _mul_up(a: Decimal, b: Decimal) -> Decimal:
    return _CTX.multiply(a, b)


def _mul_dn(a: Decimal, b: Decimal) -> Decimal:
    return _neg(_CTX.multiply(_neg(a), b))


def _div_up(a: Decimal, b: Decimal) -> Decimal:
    return _CTX.divide(a, b)


def _div_dn(a: Decimal, b: Decimal) -> Decimal:
    return _neg(_CTX.divide(_neg(a), b))


def _round_up(x: Decimal) -> Decimal:
    return _CTX.plus(x)


def _round_dn(x: Decimal) -> Decimal:
    return _neg(_CTX.plus(_neg(x)))


def _ln_up(x: Decimal) -> Decimal:
    return _CTX.next_plus(_CTX.ln(x))


def _ln_dn(x: Decimal) -> Decimal:
    return _CTX.next_minus(_CTX.ln(x))


def _exp_up(x: Decimal) -> Decimal:
    return _CTX.next_plus(_CTX.exp(x))


def _exp_dn(x: Decimal) -> Decimal:
    return _CTX.next_minus(_CTX.exp(x))


def _sqrt_up(x: Decimal) -> Decimal:
    return _CTX.next_plus(_CTX.sqrt(x))


def _sqrt_dn(x: Decimal) -> Decimal:
    return _CTX.next_minus(_CTX.sqrt(x))


def _smul_up(c: Decimal, lo: Decimal, hi: Decimal) -> Decimal:
    """An upper bound of ``c * x`` for any ``x`` in ``[lo, hi]``."""
    return _mul_up(c, hi if c >= 0 else lo)


def _sdiv_up(n: Decimal, lo: Decimal, hi: Decimal) -> Decimal:
    """An upper bound of ``n / d`` for any ``d`` in ``[lo, hi]``, ``lo`` above zero."""
    return _div_up(n, lo if n >= 0 else hi)


def _sdiv_dn(n: Decimal, lo: Decimal, hi: Decimal) -> Decimal:
    """A lower bound of ``n / d`` for any ``d`` in ``[lo, hi]``, ``lo`` above zero."""
    return _div_dn(n, hi if n >= 0 else lo)


@contextmanager
def _arithmetic() -> Iterator[None]:
    """Turn a decimal trap (overflow, a division by zero, an invalid operation) into ``FLX-4006``."""
    try:
        yield
    except ArithmeticError:
        raise FluxError(
            FLX_4006, "a decimal operation overflowed or was invalid at these parameters"
        ) from None


# ----------------------------------------------------------------------------------------------
# Events
# ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ZCDpEvent:
    """A mechanism that is ``rho``-zero-concentrated DP (``xi`` is zero)."""

    rho: Decimal


@dataclass(frozen=True)
class GaussianDpEvent:
    """Gaussian noise with a standard deviation of ``noise_multiplier`` times the sensitivity."""

    noise_multiplier: Decimal


@dataclass(frozen=True)
class DiscreteGaussianDpEvent:
    """Discrete Gaussian noise: zCDP with ``rho = sensitivity^2 / (2 sigma^2)``."""

    sigma: Decimal
    sensitivity: Decimal = _ONE


@dataclass(frozen=True)
class LaplaceDpEvent:
    """Laplace noise of scale ``noise_multiplier``, so epsilon-DP with ``1 / noise_multiplier``."""

    noise_multiplier: Decimal


@dataclass(frozen=True)
class PoissonSampledDpEvent:
    """A Gaussian mechanism run on a Poisson sample of the records."""

    sampling_probability: Decimal
    event: GaussianDpEvent


@dataclass(frozen=True)
class SelfComposedDpEvent:
    """One event run ``count`` times."""

    event: "Event"
    count: int


@dataclass(frozen=True)
class ComposedDpEvent:
    """Events run one after another."""

    events: tuple["Event", ...]


@dataclass(frozen=True)
class EpsilonDeltaDpEvent:
    """A part whose only published guarantee is an epsilon and a delta (ADR 0041 section 2)."""

    epsilon: Decimal
    delta: Decimal


Event = Union[
    ZCDpEvent,
    GaussianDpEvent,
    DiscreteGaussianDpEvent,
    LaplaceDpEvent,
    PoissonSampledDpEvent,
    SelfComposedDpEvent,
    ComposedDpEvent,
    EpsilonDeltaDpEvent,
]


def _refuse(detail: str) -> FluxError:
    return FluxError(FLX_4006, detail)


def _label(key: object) -> str:
    """A key of a document, shortened, for a message. Names only, never a value."""
    text = key if isinstance(key, str) else type(key).__name__
    return text if len(text) <= 32 else text[:32] + "..."


def _number(value: object, where: str, *, positive: bool = False, upto_one: str = "") -> Decimal:
    """Read a decimal string into a finite Decimal at or above zero, or refuse (``FLX-4006``).

    ``positive`` also refuses zero. ``upto_one`` is ``"open"`` for ``(0, 1)``-style bounds (below
    one) or ``"closed"`` for at most one.
    """
    if not isinstance(value, str):
        raise _refuse(f"{where} is not a decimal string")
    if len(value) > _MAX_TEXT or _NUMBER.fullmatch(value) is None:
        raise _refuse(f"{where} is not a decimal string of a finite, non-negative number")
    try:
        number = _PARSE.create_decimal(value)
    except ArithmeticError:
        raise _refuse(f"{where} is out of the range the arithmetic holds") from None
    mantissa = re.split("[eE]", value)[0]
    if (number.is_zero() and re.search("[1-9]", mantissa)) or (
        not number.is_zero() and number.adjusted() < _CTX.Emin
    ):
        raise _refuse(f"{where} is out of the range the arithmetic holds")
    if positive and number.is_zero():
        raise _refuse(f"{where} must be above zero")
    if upto_one == "open" and number >= 1:
        raise _refuse(f"{where} must be below one")
    if upto_one == "closed" and number > 1:
        raise _refuse(f"{where} must be at most one")
    return number


#: Each class: its required fields and its optional ones.
_FIELDS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "ZCDpEvent": (frozenset({"rho"}), frozenset({"xi"})),
    "GaussianDpEvent": (frozenset({"noise_multiplier"}), frozenset()),
    "DiscreteGaussianDpEvent": (frozenset({"sigma"}), frozenset({"sensitivity"})),
    "LaplaceDpEvent": (frozenset({"noise_multiplier"}), frozenset()),
    "PoissonSampledDpEvent": (frozenset({"sampling_probability", "event"}), frozenset()),
    "SelfComposedDpEvent": (frozenset({"event", "count"}), frozenset()),
    "ComposedDpEvent": (frozenset({"events"}), frozenset()),
    "EpsilonDeltaDpEvent": (frozenset({"epsilon", "delta"}), frozenset()),
}


def parse_event(document: Any) -> Event:
    """Read one event from its JSON form, or refuse it (``FLX-4006``).

    An event is an object ``{"class_name": <name>, <fields>}``. Numbers are decimal strings: a JSON
    number, a boolean or a float is refused. Nested events sit under ``event`` or ``events``. The
    bounds of ADR 0041 section 8 (an unknown class or field, ``xi`` above zero, a parameter that is
    negative, zero where it must be positive or not finite, a sampling probability outside
    ``(0, 1]``, a count below one, more than 65,536 events, nesting deeper than 8) are checked as the
    document is read, before any arithmetic.
    """
    return _parse(document, "event", 1, [0])


def _parse(node: Any, where: str, depth: int, counter: list[int]) -> Event:
    if depth > MAX_DEPTH:
        raise _refuse(f"{where} is nested deeper than {MAX_DEPTH}")
    counter[0] += 1
    if counter[0] > MAX_EVENTS:
        raise _refuse(f"the document holds more than {MAX_EVENTS} events")
    if not isinstance(node, Mapping):
        raise _refuse(f"{where} is not an object")
    name = node.get("class_name")
    if not isinstance(name, str) or name not in _FIELDS:
        raise _refuse(f"{where} names no class the ledger knows")
    required, optional = _FIELDS[name]
    keys = {key for key in node if key != "class_name"}
    unknown = sorted(_label(key) for key in keys if key not in required | optional)
    if unknown:
        raise _refuse(f"{where} ({name}) carries a field it does not have: {unknown[0]}")
    missing = sorted(required - keys)
    if missing:
        raise _refuse(f"{where} ({name}) lacks the field {missing[0]}")
    here = f"{where}.{name}"
    if name == "ZCDpEvent":
        if "xi" in keys and not _number(node["xi"], f"{here}.xi").is_zero():
            raise _refuse(f"{here}.xi is not zero")
        return ZCDpEvent(_number(node["rho"], f"{here}.rho"))
    if name == "GaussianDpEvent":
        return GaussianDpEvent(
            _number(node["noise_multiplier"], f"{here}.noise_multiplier", positive=True)
        )
    if name == "DiscreteGaussianDpEvent":
        sensitivity = (
            _number(node["sensitivity"], f"{here}.sensitivity", positive=True)
            if "sensitivity" in keys
            else _ONE
        )
        return DiscreteGaussianDpEvent(
            _number(node["sigma"], f"{here}.sigma", positive=True), sensitivity
        )
    if name == "LaplaceDpEvent":
        return LaplaceDpEvent(
            _number(node["noise_multiplier"], f"{here}.noise_multiplier", positive=True)
        )
    if name == "EpsilonDeltaDpEvent":
        return EpsilonDeltaDpEvent(
            _number(node["epsilon"], f"{here}.epsilon"),
            _number(node["delta"], f"{here}.delta", upto_one="open"),
        )
    if name == "PoissonSampledDpEvent":
        q = _number(node["sampling_probability"], f"{here}.sampling_probability", positive=True)
        if q > 1:
            raise _refuse(f"{here}.sampling_probability is outside (0, 1]")
        inner = _parse(node["event"], f"{here}.event", depth + 1, counter)
        if not isinstance(inner, GaussianDpEvent):
            raise _refuse(f"{here}.event is not a GaussianDpEvent")
        return PoissonSampledDpEvent(q, inner)
    if name == "SelfComposedDpEvent":
        count = node["count"]
        if not isinstance(count, str) or len(count) > _MAX_TEXT or not _COUNT.fullmatch(count):
            raise _refuse(f"{here}.count is not a whole number of at least 1 written as a string")
        return SelfComposedDpEvent(
            _parse(node["event"], f"{here}.event", depth + 1, counter), int(count)
        )
    # ComposedDpEvent
    members = node["events"]
    if not isinstance(members, (list, tuple)) or not members:
        raise _refuse(f"{here}.events is not a non-empty list")
    return ComposedDpEvent(
        tuple(
            _parse(member, f"{here}.events[{index}]", depth + 1, counter)
            for index, member in enumerate(members)
        )
    )


# ----------------------------------------------------------------------------------------------
# Constants of the arithmetic
# ----------------------------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _pi_exact() -> tuple[Decimal, Decimal]:
    """Bounds of pi at 230 digits, from Machin's formula in integers (no literal, no float)."""
    digits = 230
    scale = 10 ** (digits + 10)

    def arctan_inverse(n: int) -> int:
        x = scale // n
        total = x
        square = n * n
        k = 3
        sign = -1
        while x:
            x //= square
            total += sign * (x // k)
            sign = -sign
            k += 2
        return total

    pi = 4 * (4 * arctan_inverse(5) - arctan_inverse(239))
    slack = 10**5
    return (
        Decimal(f"{pi - slack}E-{digits + 10}"),
        Decimal(f"{pi + slack}E-{digits + 10}"),
    )


@lru_cache(maxsize=1)
def _pi_bounds() -> tuple[Decimal, Decimal]:
    """The same bounds at the ledger's 60 digits."""
    lo, hi = _pi_exact()
    return _round_dn(lo), _round_up(hi)


@lru_cache(maxsize=1)
def _sqrt2_bounds() -> tuple[Decimal, Decimal]:
    return _sqrt_dn(_TWO), _sqrt_up(_TWO)


@lru_cache(maxsize=1)
def _ln_pi_bounds() -> tuple[Decimal, Decimal]:
    """Bounds of ``ln(pi)``."""
    lo, hi = _pi_bounds()
    return _ln_dn(lo), _ln_up(hi)


@lru_cache(maxsize=1)
def _ln2_bounds() -> tuple[Decimal, Decimal]:
    return _ln_dn(_TWO), _ln_up(_TWO)


@lru_cache(maxsize=1)
def _order_constants() -> tuple[tuple[Decimal, Decimal, Decimal], ...]:
    """For each order: ``alpha - 1``, ``2 alpha - 1`` and an upper bound of ``ln(1 - 1/alpha)``."""
    rows = []
    for alpha in ORDERS:
        am1 = _CTX.subtract(alpha, _ONE)
        tam1 = _CTX.subtract(_CTX.multiply(_TWO, alpha), _ONE)
        rows.append((am1, tam1, _ln_up(_div_up(am1, alpha))))
    return tuple(rows)


# ----------------------------------------------------------------------------------------------
# The complementary error function, in bounds
# ----------------------------------------------------------------------------------------------

_SERIES_LIMIT = Decimal(3)
_SERIES_STEPS = 4000


def _erfc_series(x: Decimal) -> tuple[Decimal, Decimal]:
    """Bounds ``(lo, hi)`` of ``erfc(x)`` for ``0 <= x < 12``, at 60 digits.

    The Maclaurin series of erf has terms as large as ``exp(x^2)``, so the working precision is
    ``60 + ceil(x^2 / ln 10) + 20`` digits. Its alternating tail is bounded by the first omitted term
    once the terms decrease, and the rounding of the working arithmetic by ``(6 n + 20)`` units of
    the last place times the sum of the absolute terms.
    """
    estimate = int(_CTX.divide(_CTX.multiply(x, x), Decimal("2.302585"))) + 1
    precision = 60 + estimate + 20
    work = Context(
        prec=precision,
        rounding=ROUND_HALF_EVEN,
        Emin=_CTX.Emin,
        Emax=_CTX.Emax,
        traps=[InvalidOperation, Overflow, DivisionByZero],
    )
    x2 = work.multiply(x, x)
    unit = Decimal(f"1E-{precision - 1}")
    stop = Decimal(f"1E-{precision}")
    term = x
    signed = _ZERO
    absolute = _ZERO
    steps = 0
    tail = _ZERO
    for n in range(_SERIES_STEPS):
        t = work.divide(term, Decimal(2 * n + 1))
        signed = work.add(signed, t) if n % 2 == 0 else work.subtract(signed, t)
        absolute = work.add(absolute, t)
        steps = n + 1
        term = work.divide(work.multiply(term, x2), Decimal(n + 1))
        following = work.divide(term, Decimal(2 * n + 3))
        if Decimal(n) > x2 and following < stop:
            tail = following
            break
    else:  # pragma: no cover - the series converges long before the limit
        raise ArithmeticError("the erf series did not converge")
    budget = work.multiply(Decimal(6 * steps + 20), work.multiply(unit, absolute))
    err = work.multiply(_TWO, work.add(budget, tail))
    pi_lo, pi_hi = _pi_exact()
    c = work.divide(_TWO, work.sqrt(pi_lo))
    erf = work.multiply(c, signed)
    margin = Decimal(f"1E-{precision - 3}")
    erf_err = work.add(work.multiply(Decimal(3), err), margin)
    erf_hi = work.add(erf, erf_err)
    erf_lo = work.subtract(erf, erf_err)
    erfc_hi = work.add(work.subtract(_ONE, erf_lo), margin)
    erfc_lo = work.subtract(work.subtract(_ONE, erf_hi), margin)
    if erfc_lo < 0:
        erfc_lo = _ZERO
    return _round_dn(erfc_lo), _round_up(erfc_hi)


_CF_WIDTH = Decimal("1E-20")
_CF_START = 16
_CF_LIMIT = 8192


def _erfc_fraction(x: Decimal) -> tuple[Decimal, Decimal]:
    """Bounds ``(lo, hi)`` of ``t`` with ``erfc(x) = exp(-x^2) / (sqrt(pi) t)``, for ``x >= 3``.

    ``t_0``, where ``t_(k-1) = x + (k / 2) / t_k``: the continued fraction of Laplace for ``erfc``.
    Every tail ``t_k`` lies in ``[x, x + ((k + 1) / 2) / x]``, and ``t_(k-1)`` falls as ``t_k`` rises, so folding that interval back with directed rounding gives bounds that
    close as the depth grows. The depth doubles until the bounds are within a relative ``1e-20``, far inside every other slack of
    the curve.
    """
    depth = _CF_START
    while True:
        lo = x
        hi = _add_up(x, _div_up(_div_up(Decimal(depth + 1), _TWO), x))
        for k in range(depth, 0, -1):
            half = _div_up(Decimal(k), _TWO)
            lo, hi = _add_dn(x, _div_dn(half, hi)), _add_up(x, _div_up(half, lo))
        if _div_up(_sub_up(hi, lo), lo) <= _CF_WIDTH or depth >= _CF_LIMIT:
            return lo, hi
        depth *= 2


def _erfc_lower(y: Decimal) -> Decimal:
    """A lower bound (never below zero) of ``erfc(y)`` for ``y >= 0``."""
    if y < _SERIES_LIMIT:
        return _erfc_series(y)[0]
    _, t_hi = _erfc_fraction(y)
    log_lo = _sub_dn(_sub_dn(_neg(_mul_up(y, y)), _mul_up(_HALF, _ln_pi_bounds()[1])), _ln_up(t_hi))
    value = _exp_dn(log_lo)
    return value if value > 0 else _ZERO


def _log_erfc_upper(x: Decimal) -> Decimal:
    """An upper bound of ``ln(erfc(x))``, for any real ``x``; ``erfc`` falls as ``x`` rises."""
    if x >= _SERIES_LIMIT:
        t_lo, _ = _erfc_fraction(x)
        return _sub_up(
            _sub_up(_neg(_mul_dn(x, x)), _mul_dn(_HALF, _ln_pi_bounds()[0])), _ln_dn(t_lo)
        )
    if x >= 0:
        return _ln_up(_erfc_series(x)[1])
    # erfc(x) = 2 - erfc(-x) for a negative x.
    return _ln_up(_sub_up(_TWO, _erfc_lower(_neg(x))))


# ----------------------------------------------------------------------------------------------
# Curves
# ----------------------------------------------------------------------------------------------


def _den_bounds(sigma: Decimal) -> tuple[Decimal, Decimal]:
    """Bounds of ``2 sigma^2``."""
    lo = _mul_dn(_TWO, _mul_dn(sigma, sigma))
    hi = _mul_up(_TWO, _mul_up(sigma, sigma))
    return lo, hi


def _gaussian_curve(sigma: Decimal) -> list[Decimal]:
    den_lo, _ = _den_bounds(sigma)
    return [_div_up(alpha, den_lo) for alpha in ORDERS]


def _zc_curve(rho: Decimal) -> list[Decimal]:
    return [_mul_up(rho, alpha) for alpha in ORDERS]


def _discrete_gaussian_curve(sigma: Decimal, sensitivity: Decimal) -> list[Decimal]:
    den_lo, _ = _den_bounds(sigma)
    squared = _mul_up(sensitivity, sensitivity)
    return [_div_up(_mul_up(squared, alpha), den_lo) for alpha in ORDERS]


def _laplace_curve(scale: Decimal) -> list[Decimal]:
    """Mironov 2017, Proposition 6, with ``epsilon = 1 / scale``.

    ``eps + ln(1 + (a - 1) (exp((1 - 2a) eps) - 1) / (2a - 1)) / (a - 1)``. The inner term is
    negative, so the exponential and the logarithm are bounded above.
    """
    eps_lo = _div_dn(_ONE, scale)
    eps_hi = _div_up(_ONE, scale)
    out = []
    for (am1, tam1, _), _alpha in zip(_order_constants(), ORDERS, strict=True):
        exponent_hi = _neg(_mul_dn(tam1, eps_lo))
        e_hi = _exp_up(exponent_hi)
        u_hi = _div_up(_mul_up(am1, _sub_up(e_hi, _ONE)), tam1)
        inner = _ln_up(_add_up(_ONE, u_hi))
        out.append(_add_up(eps_hi, _div_up(inner, am1)))
    return out


@dataclass(frozen=True)
class _Sampling:
    """Bounds of the quantities one Poisson-sampled Gaussian curve reuses at every order."""

    ln_q: tuple[Decimal, Decimal]
    ln_1mq: tuple[Decimal, Decimal]
    den: tuple[Decimal, Decimal]
    z0: tuple[Decimal, Decimal]
    root: tuple[Decimal, Decimal]
    erfc: dict[Decimal, Decimal]

    def log_erfc(self, x: Decimal) -> Decimal:
        """``_log_erfc_upper(x)``, kept: one curve asks for the same point at many orders."""
        found = self.erfc.get(x)
        if found is None:
            found = self.erfc[x] = _log_erfc_upper(x)
        return found


def _sampling(q: Decimal, sigma: Decimal) -> _Sampling:
    one_minus_q = (_sub_dn(_ONE, q), _sub_up(_ONE, q))
    ln_q = (_ln_dn(q), _ln_up(q))
    ln_1mq = (_ln_dn(one_minus_q[0]), _ln_up(one_minus_q[1]))
    den = _den_bounds(sigma)
    # z0 = sigma^2 ln(1 / q - 1) + 1/2, with 1 / q - 1 = (1 - q) / q.
    ratio = (_div_dn(one_minus_q[0], q), _div_up(one_minus_q[1], q))
    ln_ratio = (_ln_dn(ratio[0]), _ln_up(ratio[1]))
    s2 = (_mul_dn(sigma, sigma), _mul_up(sigma, sigma))
    products = [(_mul_dn(a, b), _mul_up(a, b)) for a in s2 for b in ln_ratio]
    z0 = (
        _add_dn(min(p[0] for p in products), _HALF),
        _add_up(max(p[1] for p in products), _HALF),
    )
    root_two = _sqrt2_bounds()
    root = (_mul_dn(root_two[0], sigma), _mul_up(root_two[1], sigma))
    return _Sampling(ln_q, ln_1mq, den, z0, root, {})


def _log_add_up(a: Optional[Decimal], b: Decimal) -> Decimal:
    """An upper bound of ``ln(exp(a) + exp(b))``; ``a`` is ``None`` for ``ln 0``."""
    if a is None:
        return b
    high, low = (a, b) if a >= b else (b, a)
    return _add_up(high, _ln_up(_add_up(_ONE, _exp_up(_sub_up(low, high)))))


def _log_sum_up(terms: Sequence[Decimal]) -> Decimal:
    peak = max(terms)
    total = _ZERO
    for term in terms:
        total = _add_up(total, _exp_up(_sub_up(term, peak)))
    return _add_up(peak, _ln_up(total))


def _log_a_int(s: _Sampling, alpha: int) -> Decimal:
    """An upper bound of ``ln A`` for an integer order (Mironov, Talwar and Zhang 2019, section 3.3).

    ``A = sum_i C(alpha, i) q^i (1 - q)^(alpha - i) exp((i^2 - i) / (2 sigma^2))``, every term
    positive, summed in log space with every step rounded up.
    """
    terms = []
    for i in range(alpha + 1):
        c = math.comb(alpha, i)
        term = _ZERO if c == 1 else _ln_up(Decimal(c))
        if i:
            term = _add_up(term, _mul_up(Decimal(i), s.ln_q[1]))
        if alpha - i:
            term = _add_up(term, _mul_up(Decimal(alpha - i), s.ln_1mq[1]))
        if i * i - i:
            term = _add_up(term, _div_up(Decimal(i * i - i), s.den[0]))
        terms.append(term)
    return _log_sum_up(terms)


_FRAC_STEPS = 1000
_FRAC_MARGIN = Decimal(30)
_FRAC_PREFILTER = Decimal(22)


def _log_a_frac(s: _Sampling, alpha: Decimal) -> Decimal:
    """An upper bound of ``ln A`` for a fractional order, or ``Infinity`` when it does not converge.

    Section 3.3 of the paper, as ``_compute_log_a_frac`` of dp-accounting 0.7.0 computes it: two
    series over ``i`` with the generalised binomial coefficient taken in absolute value (an upper
    bound) and ``erfc`` bounded above. Like the library it stops when both term sequences fall and
    each is below ``exp(-30)`` of the total. The terms fall only as a power of ``i``, so a stricter
    stop (the 60-digit resolution needs ``exp(-140)``) is not reachable in 1000 steps; instead the
    neglected tail is allowed for: it is taken as at most ``2 (i + 1)`` times the last term of each
    series, which holds for a power of ``i`` at least quadratic (the terms fall as ``i^-(alpha + 2)``
    in every case compared with the library). That allowance, ``4 (i + 1) exp(-30)`` of the total,
    is added to the bound.
    """
    ln_half = _ln_up(_HALF)
    # The running sums are kept relative to exp(reference), the largest term so far.
    reference: Optional[Decimal] = None
    sum0 = sum1 = _ZERO
    last0: Optional[Decimal] = None
    last1: Optional[Decimal] = None
    coefficient = _ONE
    for i in range(_FRAC_STEPS):
        if i:
            factor = _CTX.subtract(alpha, Decimal(i - 1)).copy_abs()
            coefficient = _div_up(_mul_up(coefficient, factor), Decimal(i))
            ln_c = _ln_up(coefficient)
        else:
            ln_c = _ZERO
        j = _CTX.subtract(alpha, Decimal(i))
        # The side that integrates below z0.
        d0 = _add_up(
            _add_up(ln_c, _mul_up(Decimal(i), s.ln_q[1])),
            _smul_up(j, s.ln_1mq[0], s.ln_1mq[1]),
        )
        d0 = _add_up(d0, _sdiv_up(Decimal(i * i - i), s.den[0], s.den[1]))
        x0 = _sdiv_dn(_sub_dn(Decimal(i), s.z0[1]), s.root[0], s.root[1])
        log_s0 = _add_up(_add_up(d0, ln_half), s.log_erfc(x0))
        # The side that integrates above z0.
        d1 = _add_up(
            _add_up(ln_c, _smul_up(j, s.ln_q[0], s.ln_q[1])),
            _mul_up(Decimal(i), s.ln_1mq[1]),
        )
        d1 = _add_up(d1, _sdiv_up(_CTX.subtract(_CTX.multiply(j, j), j), s.den[0], s.den[1]))
        x1 = _sdiv_dn(_sub_dn(s.z0[0], j), s.root[0], s.root[1])
        log_s1 = _add_up(_add_up(d1, ln_half), s.log_erfc(x1))
        for side, log_term in ((0, log_s0), (1, log_s1)):
            if reference is None:
                reference = log_term
                sum0 = sum1 = _ZERO
            if log_term > reference:
                shrink = _exp_up(_sub_up(reference, log_term))
                sum0, sum1 = _mul_up(sum0, shrink), _mul_up(sum1, shrink)
                reference = log_term
            weight = _exp_up(_sub_up(log_term, reference))
            if side == 0:
                sum0 = _add_up(sum0, weight)
            else:
                sum1 = _add_up(sum1, weight)
        assert reference is not None
        biggest = max(log_s0, log_s1)
        if (
            last0 is not None
            and last1 is not None
            and log_s0 < last0
            and log_s1 < last1
            and biggest < _sub_dn(reference, _FRAC_PREFILTER)
        ):
            total = _add_up(reference, _ln_up(_add_up(sum0, sum1)))
            if biggest < _sub_dn(total, _FRAC_MARGIN):
                tail = _mul_up(
                    _mul_up(Decimal(4 * (i + 1)), _ONE),
                    _exp_up(_sub_up(biggest, _sub_dn(total, _ZERO))),
                )
                return _add_up(total, _ln_up(_add_up(_ONE, tail)))
        last0, last1 = log_s0, log_s1
    return _INFINITY


@lru_cache(maxsize=64)
def _poisson_gaussian_curve(q: Decimal, sigma: Decimal) -> tuple[Decimal, ...]:
    """The Renyi curve of a Gaussian run on a Poisson sample (Mironov, Talwar and Zhang 2019).

    ``q == 1`` is the Gaussian curve. Cached on its two parameters, since the result is a pure
    function of them and the fractional orders are slow.
    """
    if q == 1:
        return tuple(_gaussian_curve(sigma))
    s = _sampling(q, sigma)
    out = []
    for alpha, (am1, _, _) in zip(ORDERS, _order_constants(), strict=True):
        if alpha == alpha.to_integral_value():
            log_a = _log_a_int(s, int(alpha))
        else:
            log_a = _log_a_frac(s, alpha)
        out.append(_INFINITY if log_a.is_infinite() else _div_up(log_a, am1))
    return tuple(out)


def _sum_sorted(values: Sequence[Decimal]) -> Decimal:
    """The sum of *values*, added from the smallest, so no order of the input moves a digit."""
    total = _ZERO
    for value in sorted(values):
        total = _add_up(total, value)
    return total


def _curve(event: Event, memo: dict[Event, tuple[Decimal, ...]]) -> tuple[Decimal, ...]:
    cached = memo.get(event)
    if cached is not None:
        return cached
    out: tuple[Decimal, ...]
    if isinstance(event, ZCDpEvent):
        out = tuple(_zc_curve(event.rho))
    elif isinstance(event, GaussianDpEvent):
        out = tuple(_gaussian_curve(event.noise_multiplier))
    elif isinstance(event, DiscreteGaussianDpEvent):
        out = tuple(_discrete_gaussian_curve(event.sigma, event.sensitivity))
    elif isinstance(event, LaplaceDpEvent):
        out = tuple(_laplace_curve(event.noise_multiplier))
    elif isinstance(event, PoissonSampledDpEvent):
        out = _poisson_gaussian_curve(event.sampling_probability, event.event.noise_multiplier)
    elif isinstance(event, SelfComposedDpEvent):
        count = Decimal(event.count)
        out = tuple(_mul_up(count, value) for value in _curve(event.event, memo))
    elif isinstance(event, ComposedDpEvent):
        parts = [_curve(member, memo) for member in event.events]
        out = tuple(_sum_sorted([part[k] for part in parts]) for k in range(len(ORDERS)))
    else:
        raise _refuse(
            "an EpsilonDeltaDpEvent sits inside another event; enter it as an entry of its own"
        )
    memo[event] = out
    return out


def rdp_curve(event: Event) -> tuple[Decimal, ...]:
    """The Renyi DP curve of *event* at the 156 pinned orders: an upper bound at each order.

    A value is ``Decimal("Infinity")`` at an order where a series did not converge. An
    ``EpsilonDeltaDpEvent`` anywhere inside is refused (``FLX-4006``): it is an entry of its own
    (ADR 0041 section 4). A decimal overflow is refused the same way.
    """
    with _arithmetic():
        return _curve(event, {})


# ----------------------------------------------------------------------------------------------
# The conversion
# ----------------------------------------------------------------------------------------------


def _check_delta(delta: Decimal) -> None:
    if not isinstance(delta, Decimal) or not delta.is_finite() or not 0 < delta < 1:
        raise FluxError(FLX_4009, "a delta is not strictly between 0 and 1")


def epsilon_at(curve: Sequence[Decimal], delta_c: Decimal) -> tuple[Decimal, Decimal]:
    """Convert a curve to ``(epsilon, best_order)`` at *delta_c* (ADR 0041 section 3).

    ``e(a) = r(a) + ln(1 - 1/a) - ln(delta_c a) / (a - 1)``, rounded up, and ``e(a) = 0`` only where
    ``delta_c^2 > 1 - exp(-r(a))`` holds with the right side rounded up. The epsilon is
    ``max(0, min e(a))`` and the order is the first at which the minimum is met. A curve value of
    ``Infinity`` gives ``Infinity`` at that order. Every figure is rounded up, so the epsilon is never
    below the bound.
    """
    _check_delta(delta_c)
    if len(curve) != len(ORDERS):
        raise ValueError("a curve holds one value for each of the 156 orders")
    with _arithmetic():
        squared = _mul_dn(delta_c, delta_c)
        best: Optional[Decimal] = None
        best_order = ORDERS[0]
        for alpha, r, (am1, _, ln_part) in zip(ORDERS, curve, _order_constants(), strict=True):
            if r.is_infinite():
                value = _INFINITY
            else:
                gap = _sub_up(_ONE, _exp_dn(_neg(r)))
                if squared > gap:
                    value = _ZERO
                else:
                    ln_delta = _ln_dn(_mul_dn(delta_c, alpha))
                    value = _add_up(_add_up(r, ln_part), _div_up(_neg(ln_delta), am1))
            if best is None or value < best:
                best, best_order = value, alpha
        assert best is not None
        return (best if best > 0 else _ZERO), best_order


# ----------------------------------------------------------------------------------------------
# Entries and the total
# ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Unit:
    """A unit of privacy (ADR 0037): an expose, followed through relationships to its children.

    Kept minimal: the names are the owner's, and the ledger only compares them. A unit is *finer*
    than another when it names the same expose and stops after fewer of the relationships.
    """

    expose: str
    relationships: tuple[str, ...] = ()

    def finer_than(self, other: "Unit") -> bool:
        """Whether this unit is a strictly finer unit of *other*."""
        return (
            self.expose == other.expose
            and len(self.relationships) < len(other.relationships)
            and other.relationships[: len(self.relationships)] == self.relationships
        )


@dataclass(frozen=True)
class Stated:
    """The epsilon and delta a release states for itself."""

    epsilon: Decimal
    delta: Decimal


_COVERS = ("full", "partial")


@dataclass(frozen=True)
class Entry:
    """One release's account in a ledger.

    ``release`` is the digest of the release. ``covers`` is ``"full"`` when the event bounds
    everything the release published and ``"partial"`` when it does not, with ``leaves_out`` naming
    what. ``group_size`` is the public bound ``k`` for an entry stated at a finer unit.
    """

    release: str
    event: Event
    covers: str
    unit: Unit
    leaves_out: tuple[str, ...] = ()
    group_size: Optional[int] = None
    stated: Optional[Stated] = None

    def __post_init__(self) -> None:
        if not isinstance(self.release, str) or not self.release:
            raise ValueError("an entry names its release by a digest")
        if self.covers not in _COVERS:
            raise ValueError("an entry covers 'full' or 'partial'")
        if (self.covers == "partial") != bool(self.leaves_out):
            raise ValueError(
                "a partial entry names what it leaves out, and a full one leaves out none"
            )
        if self.group_size is not None and (
            isinstance(self.group_size, bool)
            or not isinstance(self.group_size, int)
            or self.group_size < 1
        ):
            raise ValueError("a group size is a whole number of at least 1")


@dataclass(frozen=True)
class Applied:
    """A full-cover entry as the total used it.

    ``converted`` is the ``ZCDpEvent`` an entry at a finer unit became (``rho k^2``); ``curve`` is
    the entry's own curve (``None`` for an approximate-DP part).
    """

    release: str
    event: Event
    unit: Unit
    group_size: Optional[int]
    converted: Optional[ZCDpEvent]
    curve: Optional[tuple[Decimal, ...]]


@dataclass(frozen=True)
class PartialEntry:
    """A partial-cover entry, kept apart: it never adds to the total."""

    release: str
    event: Event
    leaves_out: tuple[str, ...]


@dataclass(frozen=True)
class Total:
    """The ledger's total for its full-cover entries (ADR 0041 sections 3 and 4).

    ``epsilon`` is the conversion's epsilon plus the approximate-DP parts'. The delta is split once:
    ``delta_c`` converts the curve and ``approx_delta`` is the sum of the parts' deltas, so
    ``delta_c + approx_delta`` is at most ``delta``. ``best_order`` is ``None`` when no entry has a
    curve.
    """

    version: str
    epsilon: Decimal
    delta: Decimal
    delta_c: Decimal
    approx_delta: Decimal
    conversion_epsilon: Decimal
    approx_epsilon: Decimal
    best_order: Optional[Decimal]
    curve: tuple[Decimal, ...]
    applied: tuple[Applied, ...]
    partial: tuple[PartialEntry, ...]


def _short(release: str) -> str:
    return release if len(release) <= 24 else release[:24] + "..."


def _reduce(entry: Entry, ledger_unit: Unit) -> tuple[Event, Optional[ZCDpEvent]]:
    """The event an entry adds to the ledger at *ledger_unit*, and the conversion if there was one."""
    if entry.unit == ledger_unit:
        if entry.group_size is not None:
            raise FluxError(
                FLX_4007,
                f"the entry {_short(entry.release)} states a group size at the ledger's own unit",
            )
        return entry.event, None
    if not entry.unit.finer_than(ledger_unit):
        raise FluxError(
            FLX_4007,
            f"the entry {_short(entry.release)} is stated at a unit that is neither the ledger's "
            "nor a finer one of it",
        )
    if not isinstance(entry.event, ZCDpEvent):
        raise FluxError(
            FLX_4007,
            f"the entry {_short(entry.release)} is not a ZCDpEvent, so it cannot change unit",
        )
    if entry.group_size is None:
        raise FluxError(
            FLX_4007,
            f"the entry {_short(entry.release)} is at a finer unit and gives no public bound",
        )
    with _arithmetic():
        k = Decimal(entry.group_size)
        converted = ZCDpEvent(_mul_up(entry.event.rho, _mul_up(k, k)))
    return converted, converted


def _rho_upper(event: Event) -> Optional[Decimal]:
    """An upper bound of the rho of a zCDP-shaped event, or ``None`` for any other event."""
    if isinstance(event, ZCDpEvent):
        return event.rho
    if isinstance(event, GaussianDpEvent):
        return _div_up(_ONE, _den_bounds(event.noise_multiplier)[0])
    if isinstance(event, DiscreteGaussianDpEvent):
        squared = _mul_up(event.sensitivity, event.sensitivity)
        return _div_up(squared, _den_bounds(event.sigma)[0])
    return None


def _closed_form(rho: Decimal, delta: Decimal) -> Decimal:
    """An upper bound of ``rho + 2 sqrt(rho ln(1 / delta))`` (Bun and Steinke 2016, Prop. 1.3)."""
    inverse = _div_up(_ONE, delta)
    log_up = _ln_up(inverse)
    root = _sqrt_up(_mul_up(rho, log_up))
    return _add_up(rho, _mul_up(_TWO, root))


def check_stated(entry: Entry) -> None:
    """Refuse (``FLX-4008``) an entry whose stated epsilon is below every bound the engine knows.

    The bounds are those for the entry alone, at the stated delta and the entry's own unit: the
    ledger's conversion and, for an event that is zCDP-shaped (a ``ZCDpEvent`` or one Gaussian
    mechanism), the closed form ``rho + 2 sqrt(rho ln(1/delta))``. Stating more than the smaller of
    them is accepted: a release checked by ``flux_stats.noise`` stays accepted where the pinned
    orders make the ledger's figure the larger. An entry that states nothing, and an
    ``EpsilonDeltaDpEvent``, which is its own statement, have nothing to check.
    """
    if entry.stated is None or isinstance(entry.event, EpsilonDeltaDpEvent):
        return
    delta = entry.stated.delta
    _check_delta(delta)
    if not entry.stated.epsilon.is_finite() or entry.stated.epsilon < 0:
        raise FluxError(FLX_4008, f"the entry {_short(entry.release)} states an epsilon below zero")
    conversion, _ = epsilon_at(rdp_curve(entry.event), delta)
    floor = conversion
    with _arithmetic():
        rho = _rho_upper(entry.event)
        if rho is not None:
            floor = min(floor, _closed_form(rho, delta))
    if entry.stated.epsilon < floor:
        raise FluxError(
            FLX_4008,
            f"the entry {_short(entry.release)} states an epsilon below every bound the engine "
            "recomputes for it at the stated delta",
        )


def _read_delta(delta: Union[Decimal, str]) -> Decimal:
    value = delta if isinstance(delta, Decimal) else None
    if value is None:
        try:
            value = _number(delta, "the ledger delta")
        except FluxError:
            raise FluxError(FLX_4009, "the ledger delta is not a decimal string") from None
    _check_delta(value)
    return value


def compose(entries: Sequence[Entry], delta: Union[Decimal, str], ledger_unit: Unit) -> Total:
    """Compose the full-cover entries of a ledger into one total at *delta* (ADR 0041).

    An entry that names a release digest already seen counts once; the same digest with two different
    accounts is refused (``FLX-4006``), because neither can be taken as the release's loss. A ``partial``
    entry is returned apart and never adds. A ``full`` entry at the ledger's unit adds as it is; a
    ``ZCDpEvent`` at a finer unit with a public bound ``k`` adds as ``rho k^2``; any other unit is
    refused (``FLX-4007``). An ``EpsilonDeltaDpEvent`` adds to the conversion's epsilon, and its delta
    leaves the conversion's ``delta_c`` (``FLX-4009`` when nothing is left). A stated epsilon below
    the engine's own is refused (``FLX-4008``). The result does not depend on the order of *entries*.
    """
    total_delta = _read_delta(delta)
    if len(entries) > MAX_EVENTS:
        raise FluxError(FLX_4006, f"the ledger holds more than {MAX_EVENTS} entries")
    unique: dict[str, Entry] = {}
    for entry in entries:
        seen = unique.get(entry.release)
        if seen is None:
            unique[entry.release] = entry
        elif seen != entry:
            raise FluxError(
                FLX_4006,
                f"the release {_short(entry.release)} is listed twice with different accounts",
            )
    ordered = [unique[key] for key in sorted(unique)]
    partial = tuple(
        PartialEntry(e.release, e.event, e.leaves_out) for e in ordered if e.covers == "partial"
    )
    applied: list[Applied] = []
    curves: list[tuple[Decimal, ...]] = []
    approx: list[EpsilonDeltaDpEvent] = []
    for entry in (e for e in ordered if e.covers == "full"):
        event, converted = _reduce(entry, ledger_unit)
        check_stated(entry)
        if isinstance(event, EpsilonDeltaDpEvent):
            approx.append(event)
            applied.append(
                Applied(entry.release, entry.event, entry.unit, entry.group_size, None, None)
            )
            continue
        curve = rdp_curve(event)
        curves.append(curve)
        applied.append(
            Applied(entry.release, entry.event, entry.unit, entry.group_size, converted, curve)
        )
    with _arithmetic():
        approx_delta = _sum_sorted([e.delta for e in approx]) if approx else _ZERO
        approx_epsilon = _sum_sorted([e.epsilon for e in approx]) if approx else _ZERO
        delta_c = _sub_dn(total_delta, approx_delta)
    if delta_c <= 0:
        raise FluxError(
            FLX_4009, "the approximate-DP entries' deltas leave nothing to convert the curve at"
        )
    with _arithmetic():
        if curves:
            summed = tuple(_sum_sorted([curve[k] for curve in curves]) for k in range(len(ORDERS)))
        else:
            summed = tuple(_ZERO for _ in ORDERS)
    conversion, best_order = epsilon_at(summed, delta_c)
    with _arithmetic():
        epsilon = _add_up(conversion, approx_epsilon)
    return Total(
        version=LEDGER_VERSION,
        epsilon=epsilon,
        delta=total_delta,
        delta_c=delta_c,
        approx_delta=approx_delta,
        conversion_epsilon=conversion,
        approx_epsilon=approx_epsilon,
        best_order=best_order if curves else None,
        curve=summed,
        applied=tuple(applied),
        partial=partial,
    )


def check_stated_total(
    entries: Sequence[Entry],
    ledger_unit: Unit,
    stated_epsilon: Decimal,
    stated_delta: Union[Decimal, str],
) -> Total:
    """Refuse (``FLX-4008``) a stated total below the engine's composition of the entries it lists.

    The engine composes *entries* at the stated delta and returns its own total; a stated epsilon
    below it is refused. A stated total at or above it is accepted, and the run states the engine's
    figure.
    """
    total = compose(entries, stated_delta, ledger_unit)
    if not stated_epsilon.is_finite() or stated_epsilon < total.epsilon:
        raise FluxError(
            FLX_4008,
            "the stated total is below the engine's composition of the entries it lists",
        )
    return total
