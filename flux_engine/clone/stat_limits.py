# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The limits of the statistical window lines of ``clone verify``, and the record of how they were set (ADR 0043 section 8).

THIS FILE IS WRITTEN BY ``python -m tests.accuracy.clone.set_limits --write`` AND IS NEVER EDITED BY HAND.

Each line scores a window as a standard normal score ``z`` and runs a tabular CUSUM over the tests of
one verify: ``S+ = max(0, S+ + z - k)``, and for a two-sided line also ``S- = max(0, S- - z - k)``. A line
fails when a sum passes its limit after ``n`` tests, in a clone with ``m`` statistical lines
(:func:`~flux_engine.clone.stat_lines.limit_at`)::

    start + ln(m) + 2 ln(max(n, 12) / 12)

* Reference value ``k = 0.5``: Page's (1954) CUSUM tuned for a shift of one standard deviation, as the
  NIST/SEMATECH e-Handbook of Statistical Methods, section 6.3.2.3, gives it.
* ``start``: the smallest multiple of 0.25 for which, in every world of the simulation, the upper end of the
  95% interval of the share of lawful clones that fail is at or under 1 in 1,000 whole clones, over
  1040 tests and up to 24 lines. Past either the rate is not measured. ``tests/accuracy/clone/limits_run.json`` holds the worlds,
  the seeds, the number of clones and the rates measured.
* ``CODE_DIGEST`` is the digest of the code the limits were measured with
  (``tests/accuracy/clone/_pin.py``, ``DEPENDS_ON``). ``tests/clone/test_stat_limits_pin.py`` fails when it no
  longer matches, so a change to that code cannot leave the false-alarm rate unmeasured.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

__all__ = ["CODE_DIGEST", "LIMITS", "TESTS", "Limit"]

#: The number of tests a line of the limit-setting simulation makes.
TESTS = 1040

#: The digest of the code the limits were measured with.
CODE_DIGEST = "sha256:7ac7a3ecd793bac5a3233b735f9be1c6ce495a4f4fa31d71d24c82f77e069658"


@dataclass(frozen=True)
class Limit:
    """The reference value, where the limit starts, and whether a low score alarms too."""

    k: float
    start: float
    two_sided: bool


#: ``transitions`` is one-sided (a G statistic is only too large), ``ends`` is two-sided (too many
#: ends and too few are both a departure).
LIMITS: Dict[str, Limit] = {
    "transitions": Limit(k=0.5, start=9.25, two_sided=False),
    "ends": Limit(k=0.5, start=9.25, two_sided=True),
}
