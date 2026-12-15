# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The scan for ``scheme://`` in a text finds what an unanchored scheme pattern finds, in linear time.

``credential_value`` reads every URL in a text. Its pattern tried a scheme at each letter of a run of
letters, digits, ``+``, ``.`` and ``-``, and scanned the run to its end from each one, so a long run
took time quadratic in its length. The pattern now starts where a run starts. Both must find the same
URLs: what follows ``://`` is what the checks read.
"""

from __future__ import annotations

import random
import re
import time

import pytest

from flux_engine.core import credentials

pytestmark = pytest.mark.unit

#: The pattern as it was before: a scheme is tried at every letter.
_UNANCHORED = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"<>]+")

#: Pieces that make short texts rich in schemes, run boundaries, delimiters and near misses.
_PIECES = (
    "://", "://", "a", "Z", "0", "9", "+", ".", "-", "_", ":", "/", "@", "?", "#", " ", "'", '"',
    "<", ">", "\t", "%", "=", "http", "x1", "1x", "s3", "ab",
)  # fmt: skip


def _rests(pattern: "re.Pattern[str]", text: str) -> list[str]:
    return [match.group(0).partition("://")[2] for match in pattern.finditer(text)]


def test_the_scan_finds_the_urls_the_unanchored_pattern_finds() -> None:
    rng = random.Random(171)
    for _ in range(30_000):
        text = "".join(rng.choice(_PIECES) for _ in range(rng.randrange(0, 16)))
        assert _rests(credentials._URL_AT, text) == _rests(_UNANCHORED, text), repr(text)


@pytest.mark.parametrize(
    "text",
    [
        "https://user:pw@host/path",
        "see 9http://user@host/x and s3://bucket/key",
        "a1.b-c+d://e'f://g",
        "x://",
        "1://x",
        "-http://u:p@h",
    ],
)
def test_the_scan_agrees_on_chosen_texts(text: str) -> None:
    assert _rests(credentials._URL_AT, text) == _rests(_UNANCHORED, text)


@pytest.mark.parametrize("unit", ["a", "1", "a-", "a.", "+a", "a_", "a/"])
def test_the_scan_takes_linear_time_on_a_long_text(unit: str) -> None:
    text = unit * (200_000 // len(unit))
    started = time.perf_counter()
    assert list(credentials._URL_AT.finditer(text)) == []
    assert credentials.credential_value(text) is False
    assert time.perf_counter() - started < 2.0


def test_a_text_the_size_of_a_contract_file_is_read_in_bounded_time() -> None:
    """A contract file may hold 4 MiB, and a binding location may be all of it: seconds, not hours."""
    text = "a" * (4 * 1024 * 1024)
    started = time.perf_counter()
    assert credentials.credential_value(text) is False
    assert time.perf_counter() - started < 30.0
