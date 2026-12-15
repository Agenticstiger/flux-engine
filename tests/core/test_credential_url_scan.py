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
from typing import Callable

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


def _cpu_seconds(call: Callable[[], object], runs: int = 3) -> float:
    """The least CPU time of *runs* runs of *call*.

    CPU time and not wall-clock time, so that a machine busy with other jobs does not move it, and the
    least of several runs, so that a run which lost its core in the middle is not the one measured. A
    run that already takes seconds is not repeated.
    """
    best = float("inf")
    for _ in range(runs):
        started = time.process_time()
        call()
        elapsed = time.process_time() - started
        best = min(best, elapsed)
        if elapsed > 2.0:
            break
    return best


@pytest.mark.parametrize("unit", ["a", "1", "a-", "a.", "+a", "a_", "a/"])
def test_the_scan_takes_time_in_proportion_to_the_length_of_a_text(unit: str) -> None:
    """Twice the text takes about twice the time; a scan that starts at every character takes four times."""

    def read(length: int) -> float:
        text = unit * (length // len(unit))
        return _cpu_seconds(
            lambda: (list(credentials._URL_AT.finditer(text)), credentials.credential_value(text))
        )

    small, large = read(100_000), read(200_000)
    assert large < 3 * max(small, 0.02), (small, large)
    # A backstop that does not depend on the first reading: the scan from every character took 25 s here.
    assert large < 20.0, large


def test_a_text_the_size_of_a_contract_file_is_read_in_bounded_time() -> None:
    """A contract file may hold 4 MiB, and a binding location may be all of it: seconds, not hours."""
    text = "a" * (4 * 1024 * 1024)
    assert _cpu_seconds(lambda: credentials.credential_value(text), runs=1) < 30.0
