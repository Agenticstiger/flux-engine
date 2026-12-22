# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Settings for this package's tests, when they run without the engine's.

The engine's ``tests/conftest.py`` turns Hypothesis's per-example deadline
off for the same reason given there: under ``-n auto`` the deadline reports
scheduler contention as a property violation. These tests also run where
that file is never loaded (``make test-stats-alone``), so the profile is
registered here as well. The example budget and shrinking are untouched.

The oracles at their full draw counts carry the ``nightly`` marker and run only
where ``FLUX_STATS_NIGHTLY=1`` is set, as the nightly tier sets it
(.github/workflows/accuracy-nightly.yml); the pull request's own run, slow lane
included, keeps to the counts that fit its budget.
"""

from __future__ import annotations

import os
from typing import List

import pytest
from hypothesis import HealthCheck, settings

settings.register_profile(
    "flux-stats",
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("flux-stats")


def pytest_collection_modifyitems(config: pytest.Config, items: List[pytest.Item]) -> None:
    """Skip the nightly draws unless the nightly tier asked for them."""
    if os.environ.get("FLUX_STATS_NIGHTLY") == "1":
        return
    skip = pytest.mark.skip(reason="the nightly tier runs it, with FLUX_STATS_NIGHTLY=1")
    for item in items:
        if "nightly" in item.keywords:
            item.add_marker(skip)
