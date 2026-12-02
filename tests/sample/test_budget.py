# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A sample stays on a lean import path and within its memory budget.

The wall-clock target (1,000 rows of the FLUID 0.7.7 example, every port, in at most a second
with the process start) is measured by ``tests/bench/test_sample_cold_start.py``; this module
holds what a CI runner can check on any machine: which modules a sample loads, how many, and
the memory a request at the cells bound, and at the columns bound, holds.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from tests.sample.conftest import FIXTURES

#: Engine modules a ``fluxsim sample`` process may load: 69 when this was written.
_MOST_ENGINE_MODULES = 75

#: Modules a sample never needs: the loop's stages, the generator, the kernel's world and
#: runtime, the bundle reader, the facade, and the heavy libraries they bring.
_NOT_ON_A_SAMPLE = (
    "flux_engine.engine",
    "flux_engine.stages.plan",
    "flux_engine.stages.apply",
    "flux_engine.stages.run",
    "flux_engine.stages.verify",
    "flux_engine.generator",
    "flux_engine.world",
    "flux_engine.runtime",
    "flux_engine.seam.resolve",
    "jsonschema",
    "pyarrow",
    "duckdb",
)

_PROBE = """
import io, json, sys, contextlib
from flux_engine.cli import main
with contextlib.redirect_stdout(io.StringIO()):
    code = main(["sample", sys.argv[1], "--rows", "50", "--json"])
print("probe:" + json.dumps({
    "code": code,
    "engine": sum(1 for name in sys.modules if name.split(".")[0] == "flux_engine"),
    "loaded": [name for name in sys.argv[2].split(",") if name in sys.modules],
}))
"""


@pytest.mark.integration
def test_a_sample_loads_no_stage_of_the_loop_and_stays_within_its_module_budget() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            _PROBE,
            str(FIXTURES / "nested-0.7.7.fluid.yaml"),
            ",".join(_NOT_ON_A_SAMPLE),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    probe = json.loads(result.stdout.rpartition("probe:")[2])
    assert probe["code"] == 0, result.stdout + result.stderr
    assert probe["loaded"] == [], f"a sample imported {probe['loaded']}"
    assert (
        probe["engine"] <= _MOST_ENGINE_MODULES
    ), f"a sample loaded {probe['engine']} engine modules, above the budget of {_MOST_ENGINE_MODULES}"


@pytest.mark.slow
def test_a_request_at_the_cells_bound_holds_under_256_mib() -> None:
    import tracemalloc

    from flux_engine.sample import BOUNDS, sample_contract

    columns = [
        {"name": f"c{i}", "type": "string" if i % 2 else "decimal(18,2)"} for i in range(100)
    ]
    text = json.dumps(
        {"fluidVersion": "0.7.7", "exposes": [{"exposeId": "w", "contract": {"schema": columns}}]}
    )
    tracemalloc.start()
    try:
        document = sample_contract(text, rows=BOUNDS.max_rows, seed="m", as_of="2026-01-31")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert document["parameters"]["cells"] == BOUNDS.max_cells
    assert peak < 256 * 1024 * 1024, f"{peak / 2**20:.1f} MiB at the cells bound"


@pytest.mark.slow
def test_a_request_at_the_columns_bound_holds_under_256_mib() -> None:
    import tracemalloc

    from flux_engine.sample import BOUNDS, sample_contract

    columns = [
        {"name": f"c{i}", "type": ("int", "string", "decimal(18,2)", "date")[i % 4]}
        for i in range(BOUNDS.max_columns)
    ]
    text = json.dumps(
        {"fluidVersion": "0.7.7", "exposes": [{"exposeId": "w", "contract": {"schema": columns}}]}
    )
    rows = BOUNDS.max_cells // BOUNDS.max_columns
    tracemalloc.start()
    try:
        document = sample_contract(text, rows=rows, seed="m", as_of="2026-01-31")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert document["parameters"]["cells"] == BOUNDS.max_cells
    assert peak < 256 * 1024 * 1024, f"{peak / 2**20:.1f} MiB at the columns bound"
