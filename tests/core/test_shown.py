# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A whole number a message quotes: all of it when it is short, else its start, its end and its length.

A seed or a ceiling written with hundreds of digits is a legal integer to a loader, and a message that
quoted every digit would run to a page. ``shown_int`` keeps ``reprlib``'s rule (the first and the last
digits, with ``...`` between) and adds the digit count. It never raises: past the interpreter's limit on
integer text (``sys.get_int_max_str_digits``) ``reprlib`` itself raises on Python 3.11 and 3.12.
"""

from __future__ import annotations

import sys
from typing import Iterator

import pytest

from flux_engine.core.canonical import shown_int

pytestmark = pytest.mark.unit

#: Forty characters and under are quoted whole (``reprlib``'s own ``maxlong``).
WHOLE = 40


@pytest.fixture(autouse=True)
def _limit_is_restored() -> Iterator[None]:
    before = sys.get_int_max_str_digits()
    yield
    sys.set_int_max_str_digits(before)


def test_a_short_number_is_quoted_whole() -> None:
    for value in (0, 7, -1, 2**63, -(2**63) - 1, 10 ** (WHOLE - 1), -(10 ** (WHOLE - 2))):
        assert shown_int(value) == str(value)


def test_a_number_just_past_the_cut_is_shortened_and_says_how_long_it_was() -> None:
    assert shown_int(10**WHOLE) == "100000000000000000...0000000000000000000 (41 digits)"


def test_a_long_number_keeps_its_start_its_end_and_its_length() -> None:
    assert (
        shown_int(int("1234567890" * 40)) == "123456789012345678...2345678901234567890 (400 digits)"
    )
    assert (
        shown_int(7 * (10**400 - 1) // 9) == "777777777777777777...7777777777777777777 (400 digits)"
    )


def test_the_sign_is_kept_and_is_not_a_digit() -> None:
    assert (
        shown_int(-int("1234567890" * 40))
        == "-12345678901234567...2345678901234567890 (400 digits)"
    )


def test_a_number_past_the_interpreters_text_limit_is_bounded_and_never_raises() -> None:
    sys.set_int_max_str_digits(1000)
    assert shown_int(10**1500) == "a whole number of more than 1000 digits"
    assert shown_int(-(10**1500)) == "a whole number of more than 1000 digits"
