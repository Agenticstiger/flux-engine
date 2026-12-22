# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The pin of the statistical window lines' limits: what writes ``flux_engine/clone/stat_limits.py``, and the digest it holds.

The limits were measured by running the lines over simulated lawful clones. They stay true only while
the code that scores a window and the world they were measured over stay as they were, so the pin
holds a digest of that code (:data:`DEPENDS_ON`) and ``tests/clone/test_stat_limits_pin.py`` fails when the
digest no longer matches: the limits are then regenerated (``python -m tests.accuracy.clone.set_limits
--write``) or the change is reverted. A change to the continuation's draws, which these files do not
include, is held by the lawful-history tests of ``test_stat_lines.py`` and ``test_limits.py``, which fail
when a lawful history alarms or when several together drift from the law.

Standard library only.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Mapping

ROOT = Path(__file__).resolve().parents[3]
PIN = ROOT / "flux_engine" / "clone" / "stat_limits.py"

#: The files whose bytes the limits depend on, in the order they are digested.
DEPENDS_ON = (
    "flux_engine/clone/stat_math.py",
    "flux_engine/clone/stat_lines.py",
    "tests/accuracy/clone/_counts.py",
    "tests/accuracy/clone/_sim.py",
    "tests/accuracy/clone/_pin.py",
    "tests/accuracy/clone/set_limits.py",
    "tests/clone/_world.py",
)


def code_digest(root: Path = ROOT) -> str:
    """The sha256 of :data:`DEPENDS_ON`, each file's path and its bytes with line ends as ``\\n``."""
    digest = hashlib.sha256()
    for name in DEPENDS_ON:
        data = (root / name).read_bytes().replace(b"\r\n", b"\n")
        digest.update(f"{name}\0{len(data)}\0".encode())
        digest.update(data)
    return "sha256:" + digest.hexdigest()


_TEMPLATE = '''# Copyright 2026 Agentics Transformation Limited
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
  {tests} tests and up to 24 lines. Past either the rate is not measured. ``tests/accuracy/clone/limits_run.json`` holds the worlds,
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
TESTS = {tests}

#: The digest of the code the limits were measured with.
CODE_DIGEST = "{digest}"


@dataclass(frozen=True)
class Limit:
    """The reference value, where the limit starts, and whether a low score alarms too."""

    k: float
    start: float
    two_sided: bool


#: ``transitions`` is one-sided (a G statistic is only too large), ``ends`` is two-sided (too many
#: ends and too few are both a departure).
LIMITS: Dict[str, Limit] = {{
    "transitions": Limit(k=0.5, start={transitions}, two_sided=False),
    "ends": Limit(k=0.5, start={ends}, two_sided=True),
}}
'''


def render(starts: Mapping[str, float], tests: int, digest: str) -> str:
    """The text of ``stat_limits.py`` for these starts."""
    return _TEMPLATE.format(
        tests=tests,
        digest=digest,
        transitions=float(starts["transitions"]),
        ends=float(starts["ends"]),
    )
