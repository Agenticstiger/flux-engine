# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``run`` hands ``max_slice_bytes`` to the ``verify`` and the ``ship`` it runs.

A slice one byte over the bound is refused (``FLX-5035``) by each step, and at the bound it is
read: the bound is the caller's, not a default each step picks for itself.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.stages.run import run

from .conftest import write_committed_slice

EXPOSE_ID = "payment_recovery_moment"


@pytest.mark.parametrize("step", ["verify", "ship"])
def test_run_hands_the_slice_bound_to_the_step_that_reads_the_slice(
    bundle_dir: Path, tmp_path: Path, step: str
) -> None:
    uri = write_committed_slice(tmp_path / "slice.ndjson")
    size = (tmp_path / "slice.ndjson").stat().st_size
    out = tmp_path / "dist"

    def call(bound: int) -> str:
        """The refusal *bound* gives: `verify` raises it, `ship` returns it as its result."""
        try:
            result = run(
                bundle_dir,
                state_dir=tmp_path / f".flux-{bound}",
                verify=step == "verify",
                ship=step == "ship",
                out_dir=out if step == "ship" else None,
                committed_slice={EXPOSE_ID: uri},
                max_slice_bytes=bound,
            )
        except FluxError as error:
            return str(error)
        return "" if result.success else (result.stderr or "") + str(result.artifacts)

    refused = call(size - 1)
    assert "FLX-5035" in refused and f"larger than {size - 1} bytes" in refused
    assert not out.exists()
    assert "FLX-5035" not in call(size)
