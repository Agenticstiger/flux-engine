# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The sample mode's target: 1,000 rows of the FLUID 0.7.7 example, every port, in at most one
second of wall time with the cold process start, on a developer laptop.

Run with ``make bench`` (pytest-benchmark, in the accuracy group), alone on the machine (``HEAVY_LOCK_EXCLUSIVE=1``): the best of five
cold starts of ``fluxsim sample`` is held to the target. A runner slower than a laptop sets
``FLUX_SAMPLE_COLD_TARGET`` to its own budget in seconds.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pytest_benchmark", reason="needs pytest-benchmark (the accuracy group)")

_CONTRACT = Path(__file__).resolve().parents[1] / "fixtures" / "sample" / "nested-0.7.7.fluid.yaml"
_TARGET = float(os.environ.get("FLUX_SAMPLE_COLD_TARGET", "1.0"))


def _cold_run() -> None:
    fluxsim = Path(sys.executable).with_name("fluxsim")
    subprocess.run(
        [
            str(fluxsim),
            "sample",
            str(_CONTRACT),
            "--rows",
            "1000",
            "--seed",
            "bench",
            "--as-of",
            "2026-01-31",
            "--json",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )


@pytest.mark.slow
def test_a_cold_sample_of_the_nested_example_meets_the_target(benchmark: Any) -> None:
    _cold_run()
    benchmark.pedantic(_cold_run, rounds=5, iterations=1)
    best = benchmark.stats.stats.min
    assert best <= _TARGET, f"{best:.3f} s, above the {_TARGET:.3f} s target"
