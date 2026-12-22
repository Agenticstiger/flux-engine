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
from typing import Callable, List, Sequence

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


def _cpu_seconds(call: Callable[[], object]) -> float:
    """The CPU time of one run of *call*: not wall-clock time, so a machine busy with other jobs does not move it."""
    started = time.process_time()
    call()
    return time.process_time() - started


def _least_cpu_seconds(calls: Sequence[Callable[[], object]], rounds: int = 7) -> List[float]:
    """The least CPU time of each of *calls* over *rounds* rounds, the calls taken in turn within a round.

    The least of several rounds, so that a run which lost its core in the middle is not the one measured,
    and the calls in turn, so that a busy spell on a shared machine falls on all of them and not on the one
    that ran last. A round in which a call took seconds is the last: a scan that slow gains nothing from
    being repeated.
    """
    least = [float("inf")] * len(calls)
    for _ in range(rounds):
        slowest = 0.0
        for index, call in enumerate(calls):
            elapsed = _cpu_seconds(call)
            least[index] = min(least[index], elapsed)
            slowest = max(slowest, elapsed)
        if slowest > 2.0:
            break
    return least


def _read(text: str) -> Callable[[], object]:
    return lambda: (list(credentials._URL_AT.finditer(text)), credentials.credential_value(text))


#: The two lengths, and the limit on the ratio of the times. A text four times as long takes about four
#: times as long to scan, and a scan that starts at every character takes sixteen times as long. The limit
#: of 8 is halfway between on a log scale, a factor of two from each: wider than the noise of a runner
#: shared with other jobs, which moved a ratio of 2 to 3.08 when the lengths were 100,000 and 200,000.
_SHORT, _LONG, _LIMIT = 50_000, 200_000, 8


@pytest.mark.parametrize("unit", ["a", "1", "a-", "a.", "+a", "a_", "a/"])
def test_the_scan_takes_time_in_proportion_to_the_length_of_a_text(unit: str) -> None:
    """Four times the text takes about four times the time; a scan that starts at every character takes sixteen times."""
    short, long = _least_cpu_seconds([_read(unit * (n // len(unit))) for n in (_SHORT, _LONG)])
    assert long < _LIMIT * max(short, 0.02), (short, long)
    # A backstop that does not depend on the first reading: the scan from every character took 25 s here.
    assert long < 20.0, long


def test_a_text_the_size_of_a_contract_file_is_read_in_bounded_time() -> None:
    """A contract file may hold 4 MiB, and a binding location may be all of it: seconds, not hours."""
    text = "a" * (4 * 1024 * 1024)
    assert _cpu_seconds(lambda: credentials.credential_value(text)) < 30.0
