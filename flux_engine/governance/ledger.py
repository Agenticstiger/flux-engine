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

**What a call may ask for.** Every event checks itself as it is built, so an event made in code is held to
the rules of one read from a document. A call is held to ``MAX_EVENTS`` event nodes over all its entries,
``MAX_SAMPLED_PAIRS`` distinct Poisson-sampled pairs and ``MAX_LAPLACE_SCALES`` distinct Laplace scales
before any arithmetic (``FLX-4006``), and computes each distinct event's curve once.

**What stays outside.** The module reads no file, calls no function of the engine and nothing in the
engine calls it yet. The ledger's version, ``flux-ledger/1``, covers the orders, the curves and the
conversion written here.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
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

from flux_engine.core.digest import DIGEST_PATTERN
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

#: The bounds of ADR 0041 section 8, checked before any arithmetic. ``MAX_EVENTS`` counts event
#: nodes (one for each event object, however deep) and, in a call to ``compose``, sums over every
#: entry of the call. The two limits after it bound the work: one Poisson-sampled Gaussian curve
#: costs 0.3 to 8 seconds and one Laplace curve about 18 milliseconds, and a curve is computed once
#: for each distinct parameter set in a call.
MAX_EVENTS = 65_536
MAX_DEPTH = 8
MAX_SAMPLED_PAIRS = 4
MAX_LAPLACE_SCALES = 256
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


def _refuse(detail: str) -> FluxError:
    return FluxError(FLX_4006, detail)


def _check_decimal(
    value: object, where: str, *, positive: bool = False, upto_one: str = ""
) -> Decimal:
    """Check a number an event holds, or refuse (``FLX-4006``): the rules of the parser, for any caller.

    A ``Decimal`` that is finite and not negative, within the exponent range of the arithmetic and
    with at most 64 digits. ``positive`` also refuses zero. ``upto_one`` is ``"open"`` for a value
    below one or ``"closed"`` for at most one.
    """
    if not isinstance(value, Decimal):
        raise _refuse(f"{where} is not a Decimal")
    if not value.is_finite() or value.is_signed():
        raise _refuse(f"{where} is not a finite, non-negative number")
    if len(value.as_tuple().digits) > _MAX_TEXT:
        raise _refuse(f"{where} holds more digits than the ledger reads")
    if not value.is_zero() and not _CTX.Emin <= value.adjusted() <= _CTX.Emax:
        raise _refuse(f"{where} is out of the range the arithmetic holds")
    if positive and value.is_zero():
        raise _refuse(f"{where} must be above zero")
    if upto_one == "open" and value >= 1:
        raise _refuse(f"{where} must be below one")
    if upto_one == "closed" and value > 1:
        raise _refuse(f"{where} must be at most one")
    return value


def _sized(event: object, depth: int, nodes: int) -> None:
    """Record an event's depth and node count, refusing one past the limits (``FLX-4006``)."""
    if depth > MAX_DEPTH:
        raise _refuse(f"an event is nested deeper than {MAX_DEPTH}")
    if nodes > MAX_EVENTS:
        raise _refuse(f"an event holds more than {MAX_EVENTS} events")
    object.__setattr__(event, "depth", depth)
    object.__setattr__(event, "nodes", nodes)


# Every event checks itself as it is built, with the rules the parser applies, so an event made
# in code is held to the same bounds as one read from a document. ``depth`` and ``nodes`` come
# from the children, so nothing recursive runs on an oversized event.


@dataclass(frozen=True)
class ZCDpEvent:
    """A mechanism that is ``rho``-zero-concentrated DP (``xi`` is zero)."""

    rho: Decimal
    xi: Decimal = _ZERO
    depth: int = field(init=False, default=1, compare=False, repr=False)
    nodes: int = field(init=False, default=1, compare=False, repr=False)

    def __post_init__(self) -> None:
        _check_decimal(self.rho, "ZCDpEvent.rho")
        if not _check_decimal(self.xi, "ZCDpEvent.xi").is_zero():
            raise _refuse("ZCDpEvent.xi is not zero")


@dataclass(frozen=True)
class GaussianDpEvent:
    """Gaussian noise with a standard deviation of ``noise_multiplier`` times the sensitivity."""

    noise_multiplier: Decimal
    depth: int = field(init=False, default=1, compare=False, repr=False)
    nodes: int = field(init=False, default=1, compare=False, repr=False)

    def __post_init__(self) -> None:
        _check_decimal(self.noise_multiplier, "GaussianDpEvent.noise_multiplier", positive=True)


@dataclass(frozen=True)
class DiscreteGaussianDpEvent:
    """Discrete Gaussian noise: zCDP with ``rho = sensitivity^2 / (2 sigma^2)``."""

    sigma: Decimal
    sensitivity: Decimal = _ONE
    depth: int = field(init=False, default=1, compare=False, repr=False)
    nodes: int = field(init=False, default=1, compare=False, repr=False)

    def __post_init__(self) -> None:
        _check_decimal(self.sigma, "DiscreteGaussianDpEvent.sigma", positive=True)
        _check_decimal(self.sensitivity, "DiscreteGaussianDpEvent.sensitivity", positive=True)


@dataclass(frozen=True)
class LaplaceDpEvent:
    """Laplace noise of scale ``noise_multiplier``, so epsilon-DP with ``1 / noise_multiplier``."""

    noise_multiplier: Decimal
    depth: int = field(init=False, default=1, compare=False, repr=False)
    nodes: int = field(init=False, default=1, compare=False, repr=False)

    def __post_init__(self) -> None:
        _check_decimal(self.noise_multiplier, "LaplaceDpEvent.noise_multiplier", positive=True)


@dataclass(frozen=True)
class PoissonSampledDpEvent:
    """A Gaussian mechanism run on a Poisson sample of the records."""

    sampling_probability: Decimal
    event: GaussianDpEvent
    depth: int = field(init=False, default=1, compare=False, repr=False)
    nodes: int = field(init=False, default=1, compare=False, repr=False)

    def __post_init__(self) -> None:
        _check_decimal(
            self.sampling_probability,
            "PoissonSampledDpEvent.sampling_probability",
            positive=True,
            upto_one="closed",
        )
        if not isinstance(self.event, GaussianDpEvent):
            raise _refuse("PoissonSampledDpEvent.event is not a GaussianDpEvent")
        _sized(self, 1 + self.event.depth, 1 + self.event.nodes)


@dataclass(frozen=True)
class SelfComposedDpEvent:
    """One event run ``count`` times."""

    event: "Event"
    count: int
    depth: int = field(init=False, default=1, compare=False, repr=False)
    nodes: int = field(init=False, default=1, compare=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.event, _EVENT_TYPES):
            raise _refuse("SelfComposedDpEvent.event is not an event")
        if (
            isinstance(self.count, bool)
            or not isinstance(self.count, int)
            or not 1 <= self.count < 10**_MAX_TEXT
        ):
            raise _refuse("SelfComposedDpEvent.count is not a whole number of at least 1")
        _sized(self, 1 + self.event.depth, 1 + self.event.nodes)


@dataclass(frozen=True)
class ComposedDpEvent:
    """Events run one after another."""

    events: tuple["Event", ...]
    depth: int = field(init=False, default=1, compare=False, repr=False)
    nodes: int = field(init=False, default=1, compare=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.events, tuple) or not self.events:
            raise _refuse("ComposedDpEvent.events is not a non-empty tuple")
        if len(self.events) > MAX_EVENTS:
            raise _refuse(f"an event holds more than {MAX_EVENTS} events")
        depth = 0
        nodes = 1
        for member in self.events:
            if not isinstance(member, _EVENT_TYPES):
                raise _refuse("ComposedDpEvent.events holds a value that is not an event")
            depth = max(depth, member.depth)
            nodes += member.nodes
        _sized(self, depth + 1, nodes)


@dataclass(frozen=True)
class EpsilonDeltaDpEvent:
    """A part whose only published guarantee is an epsilon and a delta (ADR 0041 section 2)."""

    epsilon: Decimal
    delta: Decimal
    depth: int = field(init=False, default=1, compare=False, repr=False)
    nodes: int = field(init=False, default=1, compare=False, repr=False)

    def __post_init__(self) -> None:
        _check_decimal(self.epsilon, "EpsilonDeltaDpEvent.epsilon")
        _check_decimal(self.delta, "EpsilonDeltaDpEvent.delta", upto_one="open")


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

_EVENT_TYPES = (
    ZCDpEvent,
    GaussianDpEvent,
    DiscreteGaussianDpEvent,
    LaplaceDpEvent,
    PoissonSampledDpEvent,
    SelfComposedDpEvent,
    ComposedDpEvent,
    EpsilonDeltaDpEvent,
)

_SAFE_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,31}")


def _label(key: object) -> Optional[str]:
    """A key of a document for a message, only when it is a plain name: never document text."""
    return key if isinstance(key, str) and _SAFE_KEY.fullmatch(key) else None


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
    return _check_decimal(number, where, positive=positive, upto_one=upto_one)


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
    unknown = sorted((key for key in keys if key not in required | optional), key=str)
    if unknown:
        named = sorted(label for label in map(_label, unknown) if label is not None)
        if named:
            raise _refuse(f"{where} ({name}) carries a field it does not have: {named[0]}")
        raise _refuse(f"{where} ({name}) carries an unrecognised field")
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


def _laplace_curve(scale: Decimal) -> tuple[Decimal, ...]:
    """The curve of :func:`_laplace_curve_values`, kept for each scale as it is written.

    A plan composes the same entries more than once, and one scale takes about 20 milliseconds to
    bound. The curve is a pure function of the scale (the arithmetic is :data:`_CTX`, never the
    thread's), so the very values come back. The key is the scale and the way it is written:
    ``2`` and ``2.0`` are equal but are written differently, and a curve keeps the exponent of the
    scale it was made from. A computation that overflows raises and is not kept.
    """
    return _laplace_curve_of(scale, str(scale))


@lru_cache(maxsize=256)
def _laplace_curve_of(scale: Decimal, written: str) -> tuple[Decimal, ...]:
    """The curve of *scale*; *written* is its text, so equal scales written apart are kept apart."""
    return tuple(_laplace_curve_values(scale))


def _laplace_curve_values(scale: Decimal) -> list[Decimal]:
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


def _frac_terms(
    s: _Sampling, alpha: Decimal, i: int, coefficient: Decimal
) -> tuple[Decimal, Decimal, Decimal]:
    """The next coefficient and the upper bounds of ``ln`` of the two terms ``s0_i`` and ``s1_i``.

    *coefficient* is the absolute value of the generalised binomial coefficient at ``i - 1`` (one at
    ``i = 0``), rounded up.
    """
    if i:
        factor = _CTX.subtract(alpha, Decimal(i - 1)).copy_abs()
        coefficient = _div_up(_mul_up(coefficient, factor), Decimal(i))
        ln_c = _ln_up(coefficient)
    else:
        ln_c = _ZERO
    ln_half = _ln_up(_HALF)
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
    return coefficient, log_s0, log_s1


def _log_a_frac(s: _Sampling, alpha: Decimal) -> Decimal:
    """An upper bound of ``ln A`` for a fractional order, or ``Infinity`` when it does not converge.

    Section 3.3 of the paper, as ``_compute_log_a_frac`` of dp-accounting 0.7.0 computes it: two
    series over ``i`` with the generalised binomial coefficient taken in absolute value (an upper
    bound) and ``erfc`` bounded above. Like the library it stops when both term sequences fall and
    each is below ``exp(-30)`` of the total, and also only once ``i > alpha``. The terms fall only as
    a power of ``i``, so the neglected tail is allowed for, as follows.

    Each term is ``|c_i| g_i``, with ``c_i`` the binomial coefficient of ``alpha`` and ``g_i`` the
    rest. ``g_i`` does not rise with ``i`` on either side: ``f(u) = u^2 + ln erfc(u)`` falls (for
    ``u <= 0`` trivially, for ``u > 0`` because ``erfc(u) < exp(-u^2) / (u sqrt(pi))``), and both
    arguments of ``erfc`` rise with ``i``. For ``i > alpha``, ``|c_n| / |c_i| <= (i / n)^(alpha + 1)``
    (each ratio ``1 - (alpha + 1) / (m + 1)`` is at most ``(m / (m + 1))^(alpha + 1)``). So each
    side's tail beyond ``i`` is at most ``s_i i / alpha``, which is at most ``2 (i + 1) s_i`` for
    ``alpha >= 1.1``, and the two sides together add at most ``4 (i + 1) exp(-30)`` of the total.
    That allowance is added to the bound.
    """
    # The running sums are kept relative to exp(reference), the largest term so far.
    reference: Optional[Decimal] = None
    sum0 = sum1 = _ZERO
    last0: Optional[Decimal] = None
    last1: Optional[Decimal] = None
    coefficient = _ONE
    for i in range(_FRAC_STEPS):
        coefficient, log_s0, log_s1 = _frac_terms(s, alpha, i, coefficient)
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
            i > alpha
            and last0 is not None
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


def _leaf_key(leaf: Event) -> tuple[int, Decimal, Decimal]:
    """A fixed order of the leaf events of a composition, so no nesting moves a digit."""
    if isinstance(leaf, ZCDpEvent):
        return (0, leaf.rho, _ZERO)
    if isinstance(leaf, GaussianDpEvent):
        return (1, leaf.noise_multiplier, _ZERO)
    if isinstance(leaf, DiscreteGaussianDpEvent):
        return (2, leaf.sigma, leaf.sensitivity)
    if isinstance(leaf, LaplaceDpEvent):
        return (3, leaf.noise_multiplier, _ZERO)
    if isinstance(leaf, PoissonSampledDpEvent):
        return (4, leaf.sampling_probability, leaf.event.noise_multiplier)
    raise _refuse(
        "an EpsilonDeltaDpEvent sits inside another event; enter it as an entry of its own"
    )


def _flatten(event: Event, count: int, out: dict[Event, int]) -> None:
    """The leaf events of *event* with how many times each runs, through every composition.

    A leaf that appears twice is one leaf with its counts added, wherever it sits, so the curve of a
    composition does not depend on how its parts are nested. The depth is at most ``MAX_DEPTH``.
    """
    if isinstance(event, SelfComposedDpEvent):
        _flatten(event.event, count * event.count, out)
    elif isinstance(event, ComposedDpEvent):
        for member in event.events:
            _flatten(member, count, out)
    else:
        _leaf_key(event)  # refuses an EpsilonDeltaDpEvent
        out[event] = out.get(event, 0) + count


def _check_work(events: Sequence[Event]) -> None:
    """Refuse a call that asks for too much work, before any arithmetic (``FLX-4006``).

    The limits hold over every event of the call together: ``MAX_EVENTS`` event nodes,
    ``MAX_SAMPLED_PAIRS`` distinct Poisson-sampled ``(sampling probability, noise multiplier)``
    pairs and ``MAX_LAPLACE_SCALES`` distinct Laplace scales.
    """
    nodes = 0
    for event in events:
        if not isinstance(event, _EVENT_TYPES):
            raise _refuse("an entry's event is not an event")
        nodes += event.nodes
        if nodes > MAX_EVENTS:
            raise _refuse(f"the call holds more than {MAX_EVENTS} events in all its entries")
    sampled: set[tuple[Decimal, Decimal]] = set()
    scales: set[Decimal] = set()
    stack: list[Event] = list(events)
    while stack:
        node = stack.pop()
        if isinstance(node, PoissonSampledDpEvent):
            sampled.add((node.sampling_probability, node.event.noise_multiplier))
            if len(sampled) > MAX_SAMPLED_PAIRS:
                raise _refuse(
                    f"the call holds more than {MAX_SAMPLED_PAIRS} distinct Poisson-sampled "
                    "(sampling probability, noise multiplier) pairs"
                )
        elif isinstance(node, LaplaceDpEvent):
            scales.add(node.noise_multiplier)
            if len(scales) > MAX_LAPLACE_SCALES:
                raise _refuse(
                    f"the call holds more than {MAX_LAPLACE_SCALES} distinct Laplace scales"
                )
        elif isinstance(node, SelfComposedDpEvent):
            stack.append(node.event)
        elif isinstance(node, ComposedDpEvent):
            stack.extend(node.events)


#: Curves of whole events one call keeps (the oldest goes first): enough to share a repeated event,
#: few enough that a ledger of many distinct entries holds no curve for each.
_CURVE_MEMO = 256


class _Calc:
    """The curves of one call, each computed once: the one memo that composition and every stated
    check share. Built over every event of the call, which it checks against the work limits first.
    """

    def __init__(self, events: Sequence[Event]) -> None:
        _check_work(events)
        self._curves: dict[Event, tuple[Decimal, ...]] = {}
        self._leaves: dict[Event, tuple[Decimal, ...]] = {}
        self._flat: dict[Event, dict[Event, int]] = {}
        self._conversions: dict[tuple[Event, Decimal], tuple[Decimal, Decimal]] = {}

    def flat(self, event: Event) -> dict[Event, int]:
        found = self._flat.get(event)
        if found is None:
            found = {}
            _flatten(event, 1, found)
            self._flat[event] = found
        return found

    def _leaf_curve(self, leaf: Event) -> tuple[Decimal, ...]:
        if isinstance(leaf, ZCDpEvent):
            return tuple(_zc_curve(leaf.rho))
        if isinstance(leaf, GaussianDpEvent):
            return tuple(_gaussian_curve(leaf.noise_multiplier))
        if isinstance(leaf, DiscreteGaussianDpEvent):
            return tuple(_discrete_gaussian_curve(leaf.sigma, leaf.sensitivity))
        found = self._leaves.get(leaf)
        if found is None:
            if isinstance(leaf, LaplaceDpEvent):
                found = tuple(_laplace_curve(leaf.noise_multiplier))
            elif isinstance(leaf, PoissonSampledDpEvent):
                found = _poisson_gaussian_curve(
                    leaf.sampling_probability, leaf.event.noise_multiplier
                )
            else:  # pragma: no cover - _flatten refuses the other classes
                raise _refuse("an event the ledger cannot turn into a curve")
            self._leaves[leaf] = found
        return found

    def conversion(self, event: Event, delta: Decimal) -> tuple[Decimal, Decimal]:
        """``epsilon_at`` of the curve of *event* at *delta*, once for each pair in a call."""
        key = (event, delta)
        found = self._conversions.get(key)
        if found is None:
            with _arithmetic():
                curve = self.curve(event)
            found = self._conversions[key] = epsilon_at(curve, delta)
        return found

    def curve(self, event: Event) -> tuple[Decimal, ...]:
        """The curve of *event*: its leaves, each ``count`` times, added in one fixed order."""
        cached = self._curves.get(event)
        if cached is not None:
            return cached
        acc: Optional[list[Decimal]] = None
        for leaf, count in sorted(self.flat(event).items(), key=lambda item: _leaf_key(item[0])):
            curve = self._leaf_curve(leaf)
            if count != 1:
                times = Decimal(count)
                curve = tuple(_mul_up(times, value) for value in curve)
            acc = (
                list(curve)
                if acc is None
                else [_add_up(a, b) for a, b in zip(acc, curve, strict=True)]
            )
        assert acc is not None
        out = tuple(acc)
        if len(self._curves) >= _CURVE_MEMO:
            del self._curves[next(iter(self._curves))]
        self._curves[event] = out
        return out


def rdp_curve(event: Event) -> tuple[Decimal, ...]:
    """The Renyi DP curve of *event* at the 156 pinned orders: an upper bound at each order.

    A value is ``Decimal("Infinity")`` at an order where a series did not converge. An
    ``EpsilonDeltaDpEvent`` anywhere inside is refused (``FLX-4006``): it is an entry of its own
    (ADR 0041 section 4). So is an event past the work limits (``MAX_EVENTS`` nodes,
    ``MAX_SAMPLED_PAIRS`` Poisson-sampled pairs, ``MAX_LAPLACE_SCALES`` Laplace scales) and a decimal
    overflow. The curve does not depend on how the compositions inside *event* are nested.
    """
    calc = _Calc([event])
    with _arithmetic():
        return calc.curve(event)


# ----------------------------------------------------------------------------------------------
# The conversion
# ----------------------------------------------------------------------------------------------


def _check_delta(delta: Decimal) -> None:
    if not isinstance(delta, Decimal) or not delta.is_finite() or not 0 < delta < 1:
        raise FluxError(FLX_4009, "a delta is not strictly between 0 and 1")


def _gap_covers(r: Decimal, squared: Decimal) -> bool:
    """Whether ``squared <= 1 - exp(-r)`` is certain without the exponential (it only ever says yes).

    ``1 - exp(-r)`` is at least ``r - r^2 / 2`` and, for ``r >= 1``, above 0.6, so either bound
    settles the comparison for the usual curve without evaluating the exponential.
    """
    if r >= 1 and squared <= Decimal("0.6"):
        return True
    return squared <= _sub_dn(r, _div_up(_mul_up(r, r), _TWO))


@lru_cache(maxsize=1)
def _ln_orders_dn() -> tuple[Decimal, ...]:
    """A lower bound of ``ln(alpha)`` for each order.

    With a lower bound of ``ln(delta_c)`` added, rounded down, it is a lower bound of
    ``ln(delta_c * alpha)``, so one delta costs one logarithm and not one for each of the 156 orders.
    """
    return tuple(_ln_dn(alpha) for alpha in ORDERS)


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
        ln_delta_c: Optional[Decimal] = None
        rows = zip(ORDERS, curve, _order_constants(), _ln_orders_dn(), strict=True)
        for alpha, r, (am1, _, ln_part), ln_alpha in rows:
            if r.is_infinite():
                value = _INFINITY
            elif r.is_zero():
                # A curve of zero at this order is no loss at it, and the zero case holds exactly.
                value = _ZERO
            else:
                if not _gap_covers(r, squared) and squared > _sub_up(_ONE, _exp_dn(_neg(r))):
                    value = _ZERO
                else:
                    if ln_delta_c is None:
                        ln_delta_c = _ln_dn(delta_c)
                    ln_delta = _add_dn(ln_delta_c, ln_alpha)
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

    ``release`` is the digest of the release (``sha256:`` and 64 lowercase hex digits). ``event`` is
    an event of this module. Either one that is not is refused (``FLX-4006``). ``covers`` is
    ``"full"`` when the event bounds everything the release published and ``"partial"`` when it does
    not, with ``leaves_out`` naming what. ``group_size`` is the public bound ``k`` for an entry stated
    at a finer unit.
    """

    release: str
    event: Event
    covers: str
    unit: Unit
    leaves_out: tuple[str, ...] = ()
    group_size: Optional[int] = None
    stated: Optional[Stated] = None

    def __post_init__(self) -> None:
        if not isinstance(self.release, str) or DIGEST_PATTERN.fullmatch(self.release) is None:
            raise FluxError(
                FLX_4006,
                "an entry names its release by a digest: sha256: and 64 lowercase hex digits",
            )
        if not isinstance(self.event, _EVENT_TYPES):
            raise FluxError(FLX_4006, "an entry's event is not an event of the ledger")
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

    ``converted`` is the ``ZCDpEvent`` an entry at a finer unit became (``rho k^2``);
    ``recomputed`` is true when the engine computed a curve for the entry and false for an
    approximate-DP part, which adds by basic composition. The curve itself is not kept: the sum of
    the curves is ``Total.curve``.
    """

    release: str
    event: Event
    unit: Unit
    group_size: Optional[int]
    converted: Optional[ZCDpEvent]
    recomputed: bool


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

    ``complete`` is false when any partial entry is present: no total then bounds every release of
    the records (ADR 0041 section 6), so a ceiling or a floor check must read it and must not treat
    ``epsilon`` as the loss of everything released.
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
    complete: bool


def _short(release: str) -> str:
    """A release digest for a message: an entry's digest always matched the pattern, so this is safe."""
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


def _rho_of(leaf: Event) -> Optional[Decimal]:
    """An upper bound of the rho of a zCDP-shaped leaf, or ``None`` for any other leaf."""
    if isinstance(leaf, ZCDpEvent):
        return leaf.rho
    if isinstance(leaf, GaussianDpEvent):
        return _div_up(_ONE, _den_bounds(leaf.noise_multiplier)[0])
    if isinstance(leaf, DiscreteGaussianDpEvent):
        squared = _mul_up(leaf.sensitivity, leaf.sensitivity)
        return _div_up(squared, _den_bounds(leaf.sigma)[0])
    return None


def _sum_of(
    calc: _Calc, event: Event, per_leaf: Callable[[Event], Optional[Decimal]]
) -> Optional[Decimal]:
    """The sum of ``count * per_leaf(leaf)`` over the leaves of *event*, or ``None`` if one has none."""
    total = _ZERO
    for leaf, count in sorted(calc.flat(event).items(), key=lambda item: _leaf_key(item[0])):
        part = per_leaf(leaf)
        if part is None:
            return None
        total = _add_up(total, part if count == 1 else _mul_up(Decimal(count), part))
    return total


def _inverse_scale(leaf: Event) -> Optional[Decimal]:
    return _div_up(_ONE, leaf.noise_multiplier) if isinstance(leaf, LaplaceDpEvent) else None


def _closed_form(rho: Decimal, delta: Decimal) -> Decimal:
    """An upper bound of ``rho + 2 sqrt(rho ln(1 / delta))`` (Bun and Steinke 2016, Prop. 1.3)."""
    inverse = _div_up(_ONE, delta)
    log_up = _ln_up(inverse)
    root = _sqrt_up(_mul_up(rho, log_up))
    return _add_up(rho, _mul_up(_TWO, root))


def _check_stated(entry: Entry, calc: _Calc) -> None:
    """``check_stated`` over the curves of a call that are already computed."""
    if entry.stated is None:
        return
    who = f"the entry {_short(entry.release)}"
    delta, epsilon = entry.stated.delta, entry.stated.epsilon
    if not isinstance(delta, Decimal) or not delta.is_finite() or not 0 < delta < 1:
        raise FluxError(FLX_4008, f"{who}: the stated delta is not strictly between 0 and 1")
    if not isinstance(epsilon, Decimal) or not epsilon.is_finite() or epsilon < 0:
        raise FluxError(
            FLX_4008,
            f"{who}: the stated epsilon is not a finite number (it is NaN, infinite or below zero)",
        )
    if isinstance(entry.event, EpsilonDeltaDpEvent):
        # Its own (epsilon, delta) is the one bound known, and only at a delta at or above its own.
        if delta < entry.event.delta or epsilon < entry.event.epsilon:
            raise FluxError(
                FLX_4008,
                f"{who} states less than its own epsilon and delta: the event's (epsilon, delta)",
            )
        return
    conversion, _ = calc.conversion(entry.event, delta)
    known = [("the ledger's conversion", conversion)]
    with _arithmetic():
        rho = _sum_of(calc, entry.event, _rho_of)
        if rho is not None:
            known.append(
                ("the closed form rho + 2 sqrt(rho ln(1/delta))", _closed_form(rho, delta))
            )
        pure = _sum_of(calc, entry.event, _inverse_scale)
        if pure is not None:
            known.append(("the pure-DP sum of count / noise_multiplier", pure))
    if epsilon < min(value for _, value in known):
        raise FluxError(
            FLX_4008,
            f"{who} states an epsilon below every bound the engine knows for it at the stated "
            f"delta: {'; '.join(name for name, _ in known)}",
        )


def check_stated(entry: Entry) -> None:
    """Refuse (``FLX-4008``) an entry whose stated epsilon is below every bound the engine knows.

    The bounds are those for the entry alone, at the stated delta and the entry's own unit: the
    ledger's conversion; for an event made only of zCDP-shaped parts (``ZCDpEvent``,
    ``GaussianDpEvent`` and ``DiscreteGaussianDpEvent``, alone, self-composed or composed, with rho
    their sum) the closed form ``rho + 2 sqrt(rho ln(1/delta))``; and for an event made only of
    ``LaplaceDpEvent`` parts the pure-DP bound ``sum(count / noise_multiplier)``, which holds at any
    delta. Stating more than the smallest of them is accepted: a release checked by
    ``flux_stats.noise`` stays accepted where the pinned orders make the ledger's figure the larger.
    An entry that states nothing has nothing to check. An ``EpsilonDeltaDpEvent`` knows one bound,
    its own epsilon at a delta at or above its own: a stated delta below the event's, or a stated
    epsilon below it, is refused. A stated delta outside ``(0, 1)`` and a stated epsilon that is not a finite
    number at or above zero are refused here too.
    """
    _check_stated(entry, _Calc([entry.event]))


def _read_delta(delta: Union[Decimal, str]) -> Decimal:
    value = delta if isinstance(delta, Decimal) else None
    if value is None:
        try:
            value = _number(delta, "the ledger delta")
        except FluxError:
            raise FluxError(FLX_4009, "the ledger delta is not a decimal string") from None
    _check_delta(value)
    return value


def _account(entry: Entry) -> tuple[Event, Unit, Optional[int], str]:
    """What an entry says about its release's loss: the part two entries of one digest must share."""
    return (entry.event, entry.unit, entry.group_size, entry.covers)


def compose(entries: Sequence[Entry], delta: Union[Decimal, str], ledger_unit: Unit) -> Total:
    """Compose the full-cover entries of a ledger into one total at *delta* (ADR 0041).

    Before any arithmetic the call is held to the work limits (``FLX-4006``): at most ``MAX_EVENTS``
    event nodes over all its entries (full and partial), ``MAX_SAMPLED_PAIRS`` distinct
    Poisson-sampled pairs and ``MAX_LAPLACE_SCALES`` distinct Laplace scales. Each distinct event's
    curve is computed once, and the composition and every stated check share it.

    Entries that name one release digest count once when they give the same account (event, unit,
    group size and cover); each one's ``stated`` is still checked and ``leaves_out`` is the sorted
    union. The same digest with two different accounts is refused (``FLX-4006``), because neither can
    be taken as the release's loss. A ``partial`` entry is returned apart and never adds, but its
    unit and its stated epsilon are checked like any other. A ``full`` entry at the ledger's unit
    adds as it is; a ``ZCDpEvent`` at a finer unit with a public bound ``k`` adds as ``rho k^2``; any
    other unit is refused (``FLX-4007``). An ``EpsilonDeltaDpEvent`` adds to the conversion's
    epsilon, and its delta leaves the conversion's ``delta_c`` (``FLX-4009`` when nothing is left).
    A stated epsilon below the engine's own is refused (``FLX-4008``). The result does not depend on
    the order of *entries*.
    """
    total_delta = _read_delta(delta)
    if len(entries) > MAX_EVENTS:
        raise FluxError(FLX_4006, f"the ledger holds more than {MAX_EVENTS} entries")
    for item in entries:
        if not isinstance(item, Entry):
            raise FluxError(FLX_4006, "the ledger holds a value that is not an entry")
    calc = _Calc([item.event for item in entries])
    groups: dict[str, list[Entry]] = {}
    for item in entries:
        groups.setdefault(item.release, []).append(item)
    kept: list[tuple[Entry, list[Entry]]] = []
    for release in sorted(groups):
        group = groups[release]
        first = group[0]
        if any(_account(other) != _account(first) for other in group[1:]):
            raise FluxError(
                FLX_4006,
                f"the release {_short(release)} is listed twice with different accounts",
            )
        union = tuple(sorted({word for other in group for word in other.leaves_out}))
        kept.append(
            (replace(first, leaves_out=union) if union != first.leaves_out else first, group)
        )
    partial: list[PartialEntry] = []
    applied: list[Applied] = []
    running: Optional[tuple[Decimal, ...]] = None
    approx: list[EpsilonDeltaDpEvent] = []
    for entry, group in kept:
        event, converted = _reduce(entry, ledger_unit)
        for variant in group:
            _check_stated(variant, calc)
        if entry.covers == "partial":
            partial.append(PartialEntry(entry.release, entry.event, entry.leaves_out))
            continue
        if isinstance(event, EpsilonDeltaDpEvent):
            approx.append(event)
            applied.append(
                Applied(entry.release, entry.event, entry.unit, entry.group_size, None, False)
            )
            continue
        with _arithmetic():
            curve = calc.curve(event)
            # Added at once, in digest order, so no entry's curve is kept after its turn.
            running = (
                curve
                if running is None
                else tuple(_add_up(a, b) for a, b in zip(running, curve, strict=True))
            )
        applied.append(
            Applied(entry.release, entry.event, entry.unit, entry.group_size, converted, True)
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
        summed = running if running is not None else tuple(_ZERO for _ in ORDERS)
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
        best_order=best_order if running is not None else None,
        curve=summed,
        applied=tuple(applied),
        partial=tuple(partial),
        complete=not partial,
    )


def check_stated_total(
    entries: Sequence[Entry],
    ledger_unit: Unit,
    stated_epsilon: Union[Decimal, str],
    stated_delta: Union[Decimal, str],
) -> Total:
    """Refuse (``FLX-4008``) a stated total below the engine's composition of the entries it lists.

    The engine composes *entries* at the stated delta and returns its own total; a stated epsilon
    below it is refused. A stated total at or above it is accepted, and the run states the engine's
    figure. The stated epsilon is a ``Decimal`` or a decimal string (read like the delta); any other
    value, and a number that is not finite or is below zero, is refused (``FLX-4008``).
    """
    epsilon: Optional[Decimal] = None
    if isinstance(stated_epsilon, Decimal):
        epsilon = stated_epsilon
    elif isinstance(stated_epsilon, str):
        try:
            epsilon = _number(stated_epsilon, "the stated total's epsilon")
        except FluxError:
            epsilon = None
    if epsilon is None or not epsilon.is_finite() or epsilon < 0:
        raise FluxError(
            FLX_4008,
            "the stated total's epsilon is not a finite number of at least zero",
        )
    total = compose(entries, stated_delta, ledger_unit)
    if epsilon < total.epsilon:
        raise FluxError(
            FLX_4008,
            "the stated total is below the engine's composition of the entries it lists "
            "(the ledger's conversion plus the approximate-DP parts)",
        )
    return total
