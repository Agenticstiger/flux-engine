# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A whole number as a message may quote it: all of it when it is short, else its start, its end and its length.

A loader reads an integer of any length, so a seed or a ceiling written with hundreds of digits reaches a
refusal. A message that quoted every digit would run to a page, and a reader needs the range it must fall in
more than the digits it overshot by. :func:`shown_int` keeps the first and the last digits, which is the rule of
the standard library's :class:`reprlib.Repr` for an integer (``maxlong``, "digits are dropped from the middle"),
and adds the digit count.

``reprlib`` raises ``ValueError`` on Python 3.11 and 3.12, and quotes an object address on 3.13.6 and later,
for an integer with more digits than ``sys.get_int_max_str_digits()`` allows as text. A message must never raise
or carry an address, so that case is named here instead.
"""

from __future__ import annotations

import reprlib
import sys

__all__ = ["shown_int"]

#: Longer than this many characters, a number is shortened to this many (``reprlib``'s own default).
_MOST_CHARS = 40

#: ``Repr`` takes no keyword arguments before Python 3.12.
_SHORTENER = reprlib.Repr()
_SHORTENER.maxlong = _MOST_CHARS


def shown_int(value: int) -> str:
    """*value* as one short piece of text: whole to 40 characters, else its ends and its digit count.

    ``1234`` is ``1234``; a number of 400 digits is its first 18 digits, ``...``, its last 19 and
    ``(400 digits)``. A number past the interpreter's limit on integer text is named by that limit.
    """
    try:
        text = str(value)
    except ValueError:
        return f"a whole number of more than {sys.get_int_max_str_digits()} digits"
    if len(text) <= _MOST_CHARS:
        return text
    return f"{_SHORTENER.repr(value)} ({len(text.lstrip('-'))} digits)"
