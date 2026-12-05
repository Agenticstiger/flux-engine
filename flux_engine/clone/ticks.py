# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The clock arithmetic of a living clone (RFC-11 ``spec.clock``).

``spec.clock.tick`` is an ISO 8601 duration of whole days, hours, minutes or seconds. A month, a
year or a week is refused (RFC-11 names days, hours, minutes and seconds), and so is a fraction, a
zero and a negative: a tick is a fixed, positive length of time. Tick ``k``, from 1, covers
``(G + (k - 1) tick, G + k tick]`` where ``G`` is the instant, in integer milliseconds, at which the
world's history ends. Everything here is exact integer arithmetic.

The engine's own duration parser (``flux_stats.fidelity.parse_duration_ms``) also takes weeks and a
fractional second, and words its refusals for ``maxStateAge``, so this module has its own.
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

__all__ = [
    "DEFAULT_TICK",
    "NotAboveZero",
    "TickError",
    "parse_tick",
    "tick_bounds",
    "tick_of",
    "tick_through",
]

#: The tick when ``spec.clone`` is present and ``spec.clock`` is not.
DEFAULT_TICK = "P1D"

_DURATION = re.compile(
    r"\AP(?:(?P<d>[0-9]+)D)?(?:T(?:(?P<h>[0-9]+)H)?(?:(?P<m>[0-9]+)M)?(?:(?P<s>[0-9]+)S)?)?\Z"
)
_UNIT_MS = {"d": 86_400_000, "h": 3_600_000, "m": 60_000, "s": 1_000}


class TickError(ValueError):
    """A tick that is not a fixed positive length, or a position the clock cannot name."""


class NotAboveZero(TickError):
    """A duration that is fixed but zero long."""


def parse_tick(text: Optional[str] = None) -> int:
    """A tick length in milliseconds, from ``P1D``, ``PT6H``, ``P1DT12H``, ``PT90S`` and the like.

    Absent (``None``) is ``P1D``. Months, years, weeks, fractions, negatives and zero are refused,
    and so is a ``T`` with nothing after it.
    """
    raw = DEFAULT_TICK if text is None else text
    if not isinstance(raw, str):
        raise TickError(f"a tick is an ISO 8601 duration such as P1D or PT6H: {raw!r}")
    match = _DURATION.match(raw)
    if match is None or raw in ("P", "PT") or raw.endswith("T"):
        raise TickError(
            f"a tick is whole days, hours, minutes or seconds (P1D, PT6H, P1DT12H); "
            f"no month, year, week or fraction: {raw!r}"
        )
    total = sum(int(value) * _UNIT_MS[unit] for unit, value in match.groupdict().items() if value)
    if total <= 0:
        raise NotAboveZero(f"a tick is longer than zero: {raw!r}")
    return total


def _require(g_ms: int, tick_ms: int) -> None:
    if isinstance(tick_ms, bool) or not isinstance(tick_ms, int) or tick_ms <= 0:
        raise TickError("tick_ms is a whole number of milliseconds above zero")
    if isinstance(g_ms, bool) or not isinstance(g_ms, int):
        raise TickError("g_ms is a whole number of milliseconds")


def tick_bounds(g_ms: int, tick_ms: int, k: int) -> Tuple[int, int]:
    """``(start_exclusive, end_inclusive)`` of tick *k* (1 or more): ``(G + (k-1) t, G + k t]``."""
    _require(g_ms, tick_ms)
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise TickError(f"tick numbers start at 1: {k!r}")
    return g_ms + (k - 1) * tick_ms, g_ms + k * tick_ms


def tick_through(g_ms: int, tick_ms: int, t_ms: int) -> int:
    """The last tick whose end is at or before *t_ms* (0 when none is), for ``--to T``."""
    _require(g_ms, tick_ms)
    if isinstance(t_ms, bool) or not isinstance(t_ms, int):
        raise TickError("t_ms is a whole number of milliseconds")
    return max(0, (t_ms - g_ms) // tick_ms)


def tick_of(g_ms: int, tick_ms: int, instant_ms: int) -> int:
    """The tick that holds *instant_ms*, which is past ``G``: the ``k`` with ``instant`` in its range."""
    _require(g_ms, tick_ms)
    if isinstance(instant_ms, bool) or not isinstance(instant_ms, int) or instant_ms <= g_ms:
        raise TickError("an instant held by a tick is past G")
    return -((g_ms - instant_ms) // tick_ms)
