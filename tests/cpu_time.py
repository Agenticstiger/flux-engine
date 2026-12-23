# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The CPU time of a call, for a test that holds the growth of a time to a limit.

Such a test compares the times of a short and a long input. The CPU time of one run is not steady on a
machine shared with other jobs, so each time is the least of several rounds, and the calls take turns
within a round. The test does the rest: lengths far enough apart that its limit is well above the ratio of
a linear time and well under that of a quadratic one.
"""

from __future__ import annotations

import time
from typing import Callable, List, Sequence

__all__ = ["cpu_seconds", "least_cpu_seconds"]


def cpu_seconds(call: Callable[[], object]) -> float:
    """The CPU time of one run of *call*: not wall-clock time, which also counts the time other jobs had the core."""
    started = time.process_time()
    call()
    return time.process_time() - started


def least_cpu_seconds(calls: Sequence[Callable[[], object]], rounds: int) -> List[float]:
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
            elapsed = cpu_seconds(call)
            least[index] = min(least[index], elapsed)
            slowest = max(slowest, elapsed)
        if slowest > 2.0:
            break
    return least
