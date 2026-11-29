# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The dates a history lays out keep the histograms ``init`` writes for them (ADR 0017, the amendment of 2026-11-28).

A gym's passes start across eight years and hold one to five versions, and the profile publishes a histogram over
versions of the validity start, the validity end and the activation column. ``init`` writes a histogram property
for each of the three, and the run verifies against the profile: each pass takes a version count its room fits, so
the passes that start first no longer take nearly all the long chains. Under the rank coupling the histograms of the
validity end and the activation column fell outside the margin the profile declares.

A date column the history carries, and each tracked column's levels, keep their properties too.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from ._written import applied_and_verified
from .test_history_date_pairs import TIERS, _init, _profile
from .test_history_init import _bins, _ms

pytestmark = pytest.mark.integration

YEARS = [2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025]
EDGES = [_ms(year, 1, 1) for year in YEARS] + [_ms(2025, 12, 1)]

#: The contract with ``enrolled_on`` as the entity's activation column.
CONTRACT = TIERS.replace(
    "{ name: pass, type: natural, expr: pass_id }",
    "name: pass\n          type: natural\n          expr: pass_id\n"
    "          lifecycle:\n            activation: enrolled_on",
)
assert CONTRACT != TIERS

#: The dates the history lays out: the validity start, the validity end and the activation column.
LAID_OUT = ("valid_from", "valid_to", "enrolled_on")


def _dated() -> Dict[str, Any]:
    """The gym's profile whose passes start across eight years and take from 1 to 5 versions.

    Each date column of the versions publishes a histogram, as a profile does.
    """
    profile = _profile()
    table = profile["tables"]["tier_version"]
    history = table["history"]
    history["versionsPerEntity"] = _bins(["1", "2", "3", "4", "5", "6"], [200] * 5, 1000)
    history["firstStart"] = _bins(EDGES, [125] * 8, 1000)
    history["versionLength"] = _bins(["1", "30", "90"], [400, 600], 4000)
    history["chain"]["groups"][0]["levelCounts"] = [20, 10, 3940, 30]
    history["chain"]["groups"][0]["k"] = 4000
    history["lastVersion"]["groups"][0]["levelCounts"] = [100, 900]
    for name in (*LAID_OUT, "renewed_on"):
        column = table["columns"][name]
        column["statistics"] = [_bins(EDGES, [500] * 8, 4000)]
    table["rowCount"] = 3000
    return profile


def _walk(node: Any, found: List[Dict[str, Any]]) -> None:
    if isinstance(node, dict):
        if "property" in node and ("column" in node or "columns" in node):
            found.append(node)
        for value in node.values():
            _walk(value, found)
    elif isinstance(node, list):
        for value in node:
            _walk(value, found)


def _on(tmp_path: Path, column: str, kind: str = "marginalHistogram") -> List[Dict[str, Any]]:
    """Every property of *kind* on *column* that the written bundle declares."""
    found: List[Dict[str, Any]] = []
    for path in sorted((tmp_path / "bundle").glob("*.yml")):
        _walk(yaml.safe_load(path.read_text(encoding="utf-8")), found)
    return [item for item in found if item.get("property") == kind and item.get("column") == column]


def test_init_writes_the_histogram_of_each_date_the_history_lays_out_and_the_run_verifies(
    tmp_path: Path,
) -> None:
    result = _init(tmp_path, _dated(), CONTRACT)
    assert result.exit_code == 0, result.stderr
    for name in LAID_OUT:
        (written,) = _on(tmp_path, name)
        assert written["bins"][0] == "2018-01-01"
    applied_and_verified(tmp_path, "tiers.profile.json", scored=True)


def test_a_date_the_history_carries_keeps_its_histogram_and_so_do_the_tracked_levels(
    tmp_path: Path,
) -> None:
    result = _init(tmp_path, _dated(), CONTRACT)
    assert result.exit_code == 0, result.stderr
    (kept,) = _on(tmp_path, "renewed_on")
    assert kept["bins"][0] == "2018-01-01"
    for name in ("tier", "channel"):
        assert _on(tmp_path, name, "levelHistogram")
