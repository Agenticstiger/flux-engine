# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The Laplace curve of one scale is computed once and served as the same values after.

A plan composes the same ledger entries more than once, and each Laplace scale costs tens of
milliseconds to bound, so the curve is kept per scale. What is kept is the very values the
computation gives, bit for bit.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from flux_engine.governance import ledger as L

SCALES = ["0.5", "1", "1.0", "2", "2.24", "3.5", "10", "37.125", "1000", "123456.789"]


def _bit_exact(left: tuple[Decimal, ...], right: tuple[Decimal, ...]) -> bool:
    """Equal in value and in the way each is written (sign, digits and exponent)."""
    return len(left) == len(right) and all(
        a.as_tuple() == b.as_tuple() for a, b in zip(left, right, strict=True)
    )


@pytest.mark.parametrize("text", SCALES)
def test_the_kept_curve_is_the_computed_one_bit_for_bit(text: str) -> None:
    scale = Decimal(text)
    computed = tuple(L._laplace_curve_values(scale))
    kept = L._laplace_curve(scale)
    assert _bit_exact(kept, computed)
    assert _bit_exact(L._laplace_curve(scale), computed)


def test_a_curve_is_computed_once_for_a_scale_and_served_again() -> None:
    L._laplace_curve_of.cache_clear()
    scale = Decimal("7.25")
    first = L._laplace_curve(scale)
    again = L._laplace_curve(Decimal("7.25"))
    assert again is first
    info = L._laplace_curve_of.cache_info()
    assert info.misses == 1 and info.hits == 1


def test_two_scales_equal_in_value_but_written_differently_keep_their_own_curves() -> None:
    L._laplace_curve_of.cache_clear()
    plain = L._laplace_curve(Decimal("2"))
    padded = L._laplace_curve(Decimal("2.0"))
    assert _bit_exact(plain, tuple(L._laplace_curve_values(Decimal("2"))))
    assert _bit_exact(padded, tuple(L._laplace_curve_values(Decimal("2.0"))))
    assert L._laplace_curve_of.cache_info().misses == 2


def test_composing_the_same_event_twice_computes_its_curve_once() -> None:
    L._laplace_curve_of.cache_clear()
    event = L.LaplaceDpEvent(Decimal("6.5"))
    first = L.rdp_curve(event)
    second = L.rdp_curve(event)
    assert list(first) == list(second)
    info = L._laplace_curve_of.cache_info()
    assert info.misses == 1 and info.hits >= 1
