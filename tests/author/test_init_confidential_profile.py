# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim`` plans from a 1-7-0 profile whose columns were transformed before release.

A release that shipped under ``confidentiality`` scaled an amount column, shifted a date column and
permuted a category column, and coarsened its histograms. Pinned here, through ``fluxsim init``,
``plan``, ``run`` and ``verify``:

* the engine takes the 1-7-0 format as it takes 1-6-0, and plans with no refusal;
* it assumes nothing about the absolute values, the calendar or the level names of a transformed
  column: the amounts are not those of the contract, the dates are 4000 days later than any year
  the engine could assume, and no note says the engine fell back to a default.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.cli._init import run_init

from ._written import applied_and_verified, emitted_rows

pytestmark = pytest.mark.integration

CONTRACT = Path(__file__).resolve().parents[1] / "fixtures" / "confidential-init" / "gym.fluid.yml"
EXAMPLE = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "spec"
    / ("profile-1-7-confidentiality-example.json")
)
SHIFT_DAYS = 4000
#: Words a note uses when the engine fell back to a value it chose itself.
FALLBACKS = ("fallback", "fall back", "assumed window", "default bin", "default window", "2026")


def _transformed(profile: Dict[str, Any]) -> None:
    """Scale the amounts by 1.5, shift the dates by 4000 days and permute the clubs."""
    columns = profile["tables"]["dues"]["columns"]
    amount = columns["amount"]
    for name, value in (("min", "30"), ("max", "142.5"), ("sum", "13500")):
        amount["metrics"][name]["value"] = value
    mean, histogram = amount["statistics"]
    mean["groups"][0]["Sx"] = str(13500 * 65536)
    histogram["bins"] = ["30", "60", "90", "120", "150"]
    paid = columns["paid_on"]["metrics"]
    paid["min"]["value"] = str(1751328000000 + SHIFT_DAYS * 86_400_000)
    paid["max"]["value"] = str(1759276799000 + SHIFT_DAYS * 86_400_000)
    columns["club"]["statistics"][0]["groups"][0]["levelCounts"] = [20, 40, 80, 60]


def _released() -> Dict[str, Any]:
    """The example 1-7-0 profile, with its amounts, dates and clubs transformed."""
    profile = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    _transformed(profile)
    return profile


def _written(tmp_path: Path, profile: Dict[str, Any]) -> Any:
    (tmp_path / "gym.fluid.yml").write_text(CONTRACT.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "plans.profile.json").write_text(json.dumps(profile), encoding="utf-8")
    return run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "gym.fluid.yml"),
        profile=str(tmp_path / "plans.profile.json"),
    )


def _text_of(result: Any) -> str:
    return (result.stdout + result.stderr + json.dumps(result.artifacts, default=str)).lower()


def test_init_accepts_the_transformed_release_with_no_fallback(tmp_path: Path) -> None:
    result = _written(tmp_path, _released())
    assert result.exit_code == 0, result.stderr
    text = _text_of(result)
    assert not [word for word in FALLBACKS if word in text]


def test_the_release_plans_runs_and_verifies(tmp_path: Path) -> None:
    assert _written(tmp_path, _released()).exit_code == 0
    applied_and_verified(tmp_path)


def _drawn(tmp_path: Path, profile: Dict[str, Any]) -> List[List[Any]]:
    assert _written(tmp_path, profile).exit_code == 0
    rows: List[List[Any]] = emitted_rows(tmp_path, "dues", "plans.profile.json")
    assert rows
    return rows


def _pinned(rows: List[List[Any]], profile: Dict[str, Any]) -> None:
    """The draws follow the transformed profile, not the contract's example ranges."""
    # The unscaled example range is 20 to 95; the scaled profile starts at 30.
    assert min(float(row[1]) for row in rows) >= 30
    # Every date is after the shifted window's start, 4000 days past 2025-07-01.
    assert min(row[2] for row in rows) > "2035-01-01"
    counts: Dict[str, int] = {}
    for row in rows:
        counts[row[3]] = counts.get(row[3], 0) + 1
    club = profile["tables"]["dues"]["columns"]["club"]["statistics"][0]
    permuted = dict(zip(club["levels"], club["groups"][0]["levelCounts"], strict=True))
    assert counts == permuted
    assert len(counts) <= profile["confidentiality"]["coarsening"]["maxLevels"] + 1


def test_the_run_draws_the_transformed_values(tmp_path: Path) -> None:
    _pinned(_drawn(tmp_path, _released()), _released())
