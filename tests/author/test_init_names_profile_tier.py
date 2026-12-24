# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` names the tier of the profile it writes a bundle from, when it is not ``full``.

A profile of format 1-7-0 can state that its release was coarsened, that its owner transformed
columns or perturbed statistics, or both (PROFILE-SPEC section 5c). Before, the output of ``init``
was the same for all of those and for a profile of the ``full`` tier or of none, so a person could
not tell from it that the numbers they were building a bundle from are not the source's.

Pinned here, through ``run_init`` and the command line:

* a profile of the ``coarse``, ``distorted`` or ``coarse, distorted`` tier gets one ``profile tier:``
  line, ahead of the ledger's ``profile:`` line, that names the tier and what the release did;
* a profile of the ``full`` tier, and one with no block, gets no such line and no key under
  ``--json``, so the output of every such run is what it was;
* ``plan`` and ``run`` print the line ``init`` printed, once, and say nothing where ``init`` does;
* the line quotes names and numbers the profile reader has checked, never a column or a pointer.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from flux_engine.cli import main
from flux_engine.cli._init import run_init
from flux_engine.stages.plan import plan
from flux_engine.stages.run import run

pytestmark = pytest.mark.integration

CONTRACT = Path(__file__).resolve().parents[1] / "fixtures" / "confidential-init" / "gym.fluid.yml"
EXAMPLE = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "spec"
    / ("profile-1-7-confidentiality-example.json")
)
LEDGER = "profile: 13 statistics -- 13 used, 0 unused, 0 withheld"
LIMITS = "sensitive columns held to 4 bins and 3 levels, shares in steps of 0.05"
MOVED = "3 columns transformed by scale, shift, permute"


def _both(profile: Dict[str, Any]) -> None:
    """The example as it is: a release that is coarse and distorted."""


def _full(profile: Dict[str, Any]) -> None:
    """The example as a release of the ``full`` tier: no limit, no transform, no band, no mark."""
    block = profile["confidentiality"]
    block["tier"] = ["full"]
    del block["transforms"]
    del block["coarsening"]
    for entry in block["sensitiveStatistics"]:
        entry.pop("distortion", None)
        entry.pop("perturbed", None)


def _coarse(profile: Dict[str, Any]) -> None:
    """The example as a coarse release: its limits, and nothing done to a column or a cell."""
    limits = profile["confidentiality"]["coarsening"]
    _full(profile)
    block = profile["confidentiality"]
    block["tier"] = ["coarse"]
    block["coarsening"] = limits


def _distorted(profile: Dict[str, Any]) -> None:
    """The example as a distorted release: its transforms and its perturbed statistic."""
    profile["confidentiality"]["tier"] = ["distorted"]
    del profile["confidentiality"]["coarsening"]


def _only_perturbed(profile: Dict[str, Any]) -> None:
    """A distorted release that transformed no column and perturbed one statistic."""
    _distorted(profile)
    block = profile["confidentiality"]
    del block["transforms"]
    for entry in block["sensitiveStatistics"]:
        entry.pop("distortion", None)


def _one_transform(profile: Dict[str, Any]) -> None:
    """A distorted release that scaled one column and perturbed nothing."""
    _distorted(profile)
    block = profile["confidentiality"]
    block["transforms"] = [item for item in block["transforms"] if item["kind"] == "scale"]
    for entry in block["sensitiveStatistics"]:
        entry.pop("perturbed", None)
        if "/amount/" not in entry["at"]:
            entry.pop("distortion", None)


def _none(profile: Dict[str, Any]) -> None:
    """The example with no ``confidentiality`` block."""
    del profile["confidentiality"]


def _released(tmp_path: Path, shape: Callable[[Dict[str, Any]], None]) -> Dict[str, Any]:
    """The example 1-7-0 profile, reshaped, written beside the contract."""
    profile = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    shape(profile)
    (tmp_path / "gym.fluid.yml").write_text(CONTRACT.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "plans.profile.json").write_text(json.dumps(profile), encoding="utf-8")
    return profile


def _written(tmp_path: Path, shape: Callable[[Dict[str, Any]], None]) -> Any:
    _released(tmp_path, shape)
    result = run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "gym.fluid.yml"),
        profile=str(tmp_path / "plans.profile.json"),
    )
    assert result.exit_code == 0, result.stderr
    return result


def _tier_lines(stdout: str) -> List[str]:
    return [line for line in stdout.splitlines() if line.startswith("profile tier")]


@pytest.mark.parametrize(
    ("shape", "tier", "line"),
    [
        (_coarse, ["coarse"], f"profile tier: coarse ({LIMITS})"),
        (
            _distorted,
            ["distorted"],
            f"profile tier: distorted ({MOVED}; 1 statistic perturbed)",
        ),
        (
            _both,
            ["coarse", "distorted"],
            f"profile tier: coarse, distorted ({LIMITS}; {MOVED}; 1 statistic perturbed)",
        ),
        (_only_perturbed, ["distorted"], "profile tier: distorted (1 statistic perturbed)"),
        (
            _one_transform,
            ["distorted"],
            "profile tier: distorted (1 column transformed by scale)",
        ),
    ],
    ids=["coarse", "distorted", "coarse-and-distorted", "only-perturbed", "one-transform"],
)
def test_init_names_the_tier_ahead_of_the_ledger(
    tmp_path: Path, shape: Callable[[Dict[str, Any]], None], tier: List[str], line: str
) -> None:
    result = _written(tmp_path, shape)
    lines = result.stdout.splitlines()
    assert _tier_lines(result.stdout) == [line]
    assert lines[lines.index(line) + 1] == LEDGER
    assert result.artifacts["confidentiality"]["tier"] == tier


@pytest.mark.parametrize("shape", [_full, _none], ids=["full", "none"])
def test_init_says_nothing_of_the_tier_when_it_is_full_or_there_is_none(
    tmp_path: Path, shape: Callable[[Dict[str, Any]], None]
) -> None:
    result = _written(tmp_path, shape)
    assert _tier_lines(result.stdout) == []
    assert "tier" not in result.stdout
    assert "confidentiality" not in result.artifacts


@pytest.mark.parametrize(
    "shape",
    [_coarse, _distorted, _both, _only_perturbed, _full, _none],
    ids=["coarse", "distorted", "coarse-and-distorted", "only-perturbed", "full", "none"],
)
def test_plan_and_run_print_the_line_init_printed(
    tmp_path: Path, shape: Callable[[Dict[str, Any]], None]
) -> None:
    said = _tier_lines(_written(tmp_path, shape).stdout)
    bundle, profile = tmp_path / "bundle", tmp_path / "plans.profile.json"
    for name, stage in (("plan", plan), ("run", run)):
        done = stage(bundle, state_dir=tmp_path / name, profile=profile)
        assert done.success, done.stderr
        assert _tier_lines(done.stdout) == said, name
        assert said or "profile tier" not in done.stdout


def test_the_line_and_the_key_name_no_column_and_no_pointer(tmp_path: Path) -> None:
    result = _written(tmp_path, _both)
    (line,) = _tier_lines(result.stdout)
    for name in ("amount", "club", "paid_on", "dues", "/tables"):
        assert name not in line
    report = result.artifacts["confidentiality"]
    assert report["coarsening"] == {"maxBins": 4, "maxLevels": 3, "shareStep": "0.05"}
    assert report["perturbed"] == ["/tables/dues/columns/club/statistics/0"]
    assert [item["kind"] for item in report["transforms"]] == ["scale", "permute", "shift"]
    assert [item.get("distortion") for item in report["transforms"]] == ["5andOver", None, None]


def test_the_json_output_holds_the_report_of_a_tiered_profile_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, shape, held in (("tiered", _both, True), ("plain", _full, False)):
        folder = tmp_path / name
        folder.mkdir()
        _released(folder, shape)
        capsys.readouterr()
        code = main(
            [
                "init",
                str(folder / "bundle"),
                "--contract",
                str(folder / "gym.fluid.yml"),
                "--profile",
                str(folder / "plans.profile.json"),
                "--json",
            ]
        )
        out = capsys.readouterr().out
        assert code == 0, out
        artifacts = json.loads(out)["artifacts"]
        assert ("confidentiality" in artifacts) is held
        if held:
            assert artifacts["confidentiality"]["tier"] == ["coarse", "distorted"]
            assert artifacts["confidentiality"]["classification"] == "confidential"


def test_the_reader_still_refuses_a_block_that_contradicts_its_tier(tmp_path: Path) -> None:
    """``init`` names a tier only for a block the profile reader accepts."""

    def contradicting(profile: Dict[str, Any]) -> None:
        profile["confidentiality"]["tier"] = ["full"]

    _released(tmp_path, contradicting)
    result = run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "gym.fluid.yml"),
        profile=str(tmp_path / "plans.profile.json"),
    )
    assert result.exit_code == 1
    assert "profile tier" not in result.stdout + result.stderr
    assert not (tmp_path / "bundle").exists()
