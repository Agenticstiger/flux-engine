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
from .test_history_init import NAMESPACE, _bins, _ms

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


@pytest.fixture(scope="module")
def written(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The folder ``init`` wrote the gym's bundle into from the dated profile, once for this file."""
    folder = tmp_path_factory.mktemp("dated")
    result = _init(folder, _dated(), CONTRACT)
    assert result.exit_code == 0, result.stderr
    return folder


def _on(folder: Path, column: str, kind: str = "marginalHistogram") -> List[Dict[str, Any]]:
    """Every property of *kind* on *column* that the bundle declares for the versions."""
    text = (folder / "bundle" / "simulation.flux.yml").read_text(encoding="utf-8")
    emit = yaml.safe_load(text)["extensions"][NAMESPACE]["emits"]["tier_version"]
    return [
        item
        for item in emit["fidelity"]["properties"]
        if item.get("property") == kind and item.get("column") == column
    ]


def test_init_writes_the_histogram_of_each_date_the_history_lays_out_and_the_run_verifies(
    written: Path,
) -> None:
    for name in LAID_OUT:
        (declared,) = _on(written, name)
        assert declared["bins"][0] == "2018-01-01"
    applied_and_verified(written, "tiers.profile.json", scored=True)


def test_a_date_the_history_carries_keeps_its_histogram_and_so_do_the_tracked_levels(
    written: Path,
) -> None:
    (kept,) = _on(written, "renewed_on")
    assert kept["bins"][0] == "2018-01-01"
    for name in ("tier", "channel"):
        assert len(_on(written, name, "levelHistogram")) == 1
