# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``verify`` reports the confidentiality block of the profile it scores against (PROFILE-SPEC 5c).

The report names the classification, the tier, the transforms (table, column, kind, family, and the
widest distortion band of a scaled column) and the JSON pointers of the perturbed statistics, beside
the grade. It holds no factor, offset, permutation
or value, and a verify of a profile without the block prints and emits what it did before.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from flux_engine.stages._confidentiality import verify_report
from flux_engine.stages.run import run
from flux_engine.stages.verify import verify
from flux_stats.profile import parse_profile
from tests.sinks._confidential import PROFILE, profile_document, written

pytestmark = pytest.mark.integration

PERTURBED = "/tables/dues/columns/club/statistics/0"


def _verified(tmp_path: Path, *, block: bool) -> Any:
    bundle = written(tmp_path, block=block)
    state = tmp_path / "state"
    profile = tmp_path / PROFILE
    done = run(bundle, state_dir=state, profile=profile)
    assert done.success, done.stderr
    run_id = str(done.artifacts["plan"]["run_id"])
    result = verify(bundle, run_id=run_id, state_dir=state, profile=profile)
    assert result.success, result.stderr
    return result


@pytest.fixture(scope="module")
def with_block(tmp_path_factory: pytest.TempPathFactory) -> Any:
    return _verified(tmp_path_factory.mktemp("held"), block=True)


def test_the_json_report_names_the_block(with_block: Any) -> None:
    assert with_block.artifacts["confidentiality"] == {
        "classification": "confidential",
        "tier": ["coarse", "distorted"],
        "transforms": [
            {
                "table": "dues",
                "column": "amount",
                "kind": "scale",
                "family": "dues-amounts",
                "distortion": "5andOver",
            },
            {"table": "dues", "column": "club", "kind": "permute", "family": "clubs"},
            {"table": "dues", "column": "paid_on", "kind": "shift", "family": "dues-dates"},
        ],
        "perturbed": [PERTURBED],
    }


def test_the_text_names_the_block_beside_the_scorecard(with_block: Any) -> None:
    text = with_block.stdout
    assert "confidentiality: confidential, tier coarse,distorted" in text
    lines = [line.strip() for line in text.splitlines()]
    assert "transform dues.amount: scale, family dues-amounts, distortion 5andOver" in lines
    assert "transform dues.club: permute, family clubs" in lines
    assert "transform dues.paid_on: shift, family dues-dates" in lines
    assert f"perturbed statistic {PERTURBED}" in text
    assert text.index("confidentiality:") < text.index("scorecard")


def test_the_report_holds_no_value_of_the_profile(with_block: Any) -> None:
    held = json.dumps(with_block.artifacts["confidentiality"])
    for word in ("factor", "offset", "permutation", "levelCounts"):
        assert word not in held


def test_a_profile_without_the_block_adds_no_key_and_no_line(tmp_path: Path) -> None:
    result = _verified(tmp_path, block=False)
    assert "confidentiality" not in result.artifacts
    assert "confidentiality" not in result.stdout


def test_a_name_with_a_line_break_forges_no_line_of_the_report() -> None:
    from flux_engine.stages._confidentiality import report_lines

    forged = "amount\n  threshold overall: met"
    lines = report_lines(
        {
            "classification": "confidential",
            "tier": ["distorted"],
            "transforms": [{"table": "dues", "column": forged, "kind": "scale", "family": "f"}],
            "perturbed": ["/queries/0\n  threshold overall: met"],
        }
    )
    assert all("\n" not in line for line in lines)
    assert not [line for line in lines if line.startswith("  threshold overall")]


def _bands(bands: List[Optional[str]]) -> Dict[str, Any]:
    """The transform entry of ``dues.amount`` when its statistics carry *bands*, ``None`` for a perturbed one."""
    document = profile_document(block=True)
    own = [
        entry
        for entry in document["confidentiality"]["sensitiveStatistics"]
        if entry["at"].startswith("/tables/dues/columns/amount/")
    ]
    for entry, band in zip(own, bands * len(own), strict=False):
        entry.pop("distortion")
        entry.update({"perturbed": True} if band is None else {"distortion": band})
    report = verify_report(parse_profile(document))
    assert report is not None
    found: Dict[str, Any] = next(e for e in report["transforms"] if e["column"] == "amount")
    return found


@pytest.mark.parametrize(
    ("bands", "widest"),
    [
        (["under2"], "under2"),
        (["under2", "2to5"], "2to5"),
        (["5andOver", "2to5", "under2"], "5andOver"),
        ([None, "under2"], "under2"),
    ],
)
def test_the_band_is_the_widest_of_the_columns_own_statistics(
    bands: List[Optional[str]], widest: str
) -> None:
    assert _bands(bands)["distortion"] == widest


def test_a_scaled_column_whose_every_statistic_is_perturbed_has_no_band() -> None:
    assert "distortion" not in _bands([None])
