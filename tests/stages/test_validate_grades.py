# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``validate --contract C --profile P`` reads the grade floor before any bundle exists (``FLX-4005``).

A contract that labels columns with a sensitivity needs a run graded at least as strong as the
label sets, and the grade is the profile's. This checks the two against each other from the
contract and the profile alone: no bundle is read, nothing is written, and the refusal is the one
``plan`` gives, with every column below its minimum named.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Dict, List

import pytest

from flux_engine.cli import main
from flux_engine.core.errors import FluxError
from flux_engine.stages.validate import check_contract_grades, validate_grades

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
GYM = FIXTURES / "gym-membership-history"


def _labelled(tmp_path: Path, labels: Dict[str, str]) -> Path:
    """The gym contract with each named column of its one expose labelled."""
    text = (GYM / "contract.fluid.yaml").read_text(encoding="utf-8")
    for column, label in labels.items():
        marker = f"    - name: {column}\n"
        assert marker in text
        text = text.replace(marker, f"{marker}      sensitivity: {label}\n")
    path = tmp_path / "gym.fluid.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _private_profile(tmp_path: Path) -> Path:
    """A profile whose every statistic is released under noise, so it grades P3.

    The grade reads the profile's release and nothing of the contract it is paired with.
    """
    path = tmp_path / "private.profile.json"
    shutil.copy(FIXTURES / "private-telco" / "telco.profile.json", path)
    return path


def _listing(root: Path) -> List[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*"))


def test_an_ordinary_profile_is_refused_for_a_restricted_column(tmp_path: Path) -> None:
    contract = _labelled(tmp_path, {"tier": "restricted"})
    before = _listing(tmp_path)
    result = validate_grades(contract, GYM / "profile.json")
    assert result.exit_code == 1
    assert result.error_code == "FLX-4005"
    assert "membership_version.tier" in result.stderr
    assert _listing(tmp_path) == before


def test_every_column_below_its_floor_is_named(tmp_path: Path) -> None:
    contract = _labelled(tmp_path, {"tier": "restricted", "plan": "pii", "is_current": "none"})
    result = validate_grades(contract, GYM / "profile.json")
    assert result.error_code == "FLX-4005"
    assert "membership_version.tier" in result.stderr
    assert "membership_version.plan" in result.stderr
    assert "is_current" not in result.stderr


def test_the_refusal_is_the_one_plan_gives(tmp_path: Path) -> None:
    contract = _labelled(tmp_path, {"tier": "restricted"})
    with pytest.raises(FluxError) as refused:
        check_contract_grades(contract, GYM / "profile.json")
    assert refused.value.code.code == "FLX-4005"
    assert "below" in str(refused.value)


def test_a_private_release_that_meets_the_floor_passes(tmp_path: Path) -> None:
    contract = _labelled(tmp_path, {"tier": "restricted", "plan": "pii"})
    profile = _private_profile(tmp_path)
    before = _listing(tmp_path)
    result = validate_grades(contract, profile)
    assert result.exit_code == 0, result.stderr
    assert "valid" in result.stdout
    assert result.artifacts["grade"] == "P3"
    assert result.artifacts["labelledColumns"] == 2
    assert _listing(tmp_path) == before


def test_a_pass_says_the_ledger_ceiling_was_not_checked(tmp_path: Path) -> None:
    contract = _labelled(tmp_path, {"tier": "restricted", "plan": "pii"})
    result = validate_grades(contract, _private_profile(tmp_path))
    assert result.exit_code == 0, result.stderr
    assert result.artifacts["ledgerCeilingChecked"] is False
    assert "privacy ledger ceiling was not checked, because it needs a Simulation" in result.stdout


def test_a_pass_says_what_a_simulation_would_still_check(tmp_path: Path) -> None:
    contract = _labelled(tmp_path, {"tier": "restricted"})
    result = validate_grades(contract, _private_profile(tmp_path))
    assert result.exit_code == 0, result.stderr
    for key in ("raisedFloorsChecked", "referenceExposesChecked", "generatorGradesChecked"):
        assert result.artifacts[key] is False
    assert "the floors a Simulation raises" in result.stdout
    assert "a labelled column of a reference expose" in result.stdout
    assert "a generator plugin that lowers the grade" in result.stdout


def test_a_pass_validates_against_the_result_schema(tmp_path: Path) -> None:
    from jsonschema import Draft202012Validator

    from flux_engine.engine import envelope
    from flux_engine.result_format import result_schema

    contract = _labelled(tmp_path, {"tier": "restricted"})
    document = envelope(validate_grades(contract, _private_profile(tmp_path)))
    Draft202012Validator(result_schema("validate")).validate(document)
    assert document["artifacts"]["labelledColumns"] == 1
    bad = json.loads(json.dumps(document))
    bad["artifacts"]["grade"] = 3
    assert list(Draft202012Validator(result_schema("validate")).iter_errors(bad))


@pytest.mark.parametrize("label", ["PII", "'pii '", "secret"])
def test_a_label_fluid_does_not_define_is_refused_as_a_bundle_refuses_it(
    tmp_path: Path, label: str
) -> None:
    contract = _labelled(tmp_path, {"tier": label})
    result = validate_grades(contract, _private_profile(tmp_path))
    assert result.exit_code == 1
    assert result.error_code == "FLX-3105"
    assert "sensitivity" in result.stderr
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    shutil.copy(contract, bundle / "gym.fluid.yaml")
    from flux_engine.seam.resolve import load_bundle

    with pytest.raises(FluxError) as refused:
        load_bundle(bundle)
    assert refused.value.code.code == "FLX-3105"
    assert "fails FLUID 0.7.7" in str(refused.value) and "fails FLUID 0.7.7" in result.stderr


def test_a_non_string_expose_id_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "c.fluid.yaml"
    text = (GYM / "contract.fluid.yaml").read_text(encoding="utf-8")
    path.write_text(text.replace("- exposeId: membership_version", "- exposeId: 5", 1), "utf-8")
    result = validate_grades(path, GYM / "profile.json")
    assert result.exit_code == 1
    assert result.error_code == "FLX-3105"


@pytest.mark.parametrize(
    "head",
    ["  contract: abc\n", "  contract: [1]\n", "  contract:\n    schema: 5\n"],
    ids=["a string", "a list", "a schema that is a number"],
)
def test_a_malformed_expose_shape_is_a_refusal(tmp_path: Path, head: str) -> None:
    path = tmp_path / "c.fluid.yaml"
    text = (GYM / "contract.fluid.yaml").read_text(encoding="utf-8")
    marker = "  contract:\n    schema:\n"
    assert marker in text
    path.write_text(text.replace(marker, f"{head}  zz:\n    schema:\n", 1), encoding="utf-8")
    result = validate_grades(path, GYM / "profile.json")
    assert result.exit_code == 1
    assert result.stderr
    with pytest.raises(FluxError):
        check_contract_grades(path, GYM / "profile.json")


def test_a_contract_that_labels_nothing_passes_at_any_grade(tmp_path: Path) -> None:
    result = validate_grades(GYM / "contract.fluid.yaml", GYM / "profile.json")
    assert result.exit_code == 0, result.stderr
    assert result.artifacts["labelledColumns"] == 0


def test_a_contract_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    result = validate_grades(tmp_path / "missing.fluid.yaml", GYM / "profile.json")
    assert result.exit_code == 1
    assert "cannot read the contract" in result.stderr


def test_the_command_refuses_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    contract = _labelled(tmp_path, {"tier": "restricted"})
    before = _listing(tmp_path)
    assert (
        main(["validate", "--contract", str(contract), "--profile", str(GYM / "profile.json")]) == 1
    )
    assert "FLX-4005" in capsys.readouterr().err
    assert _listing(tmp_path) == before


def test_the_command_says_valid_for_a_private_release(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    contract = _labelled(tmp_path, {"tier": "restricted"})
    profile = _private_profile(tmp_path)
    assert main(["validate", "--contract", str(contract), "--profile", str(profile)]) == 0
    out = capsys.readouterr().out
    assert "valid" in out and "privacy ledger ceiling was not checked" in out


def test_the_command_prints_the_validate_envelope_as_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    contract = _labelled(tmp_path, {"tier": "restricted"})
    profile = _private_profile(tmp_path)
    assert main(["validate", "--contract", str(contract), "--profile", str(profile), "--json"]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["stage"] == "validate"
    assert document["ok"] is True
    assert document["artifacts"]["grade"] == "P3"
    assert document["artifacts"]["fluidDocuments"] == 1
    assert document["artifacts"]["ledgerCeilingChecked"] is False


def test_a_bundle_and_a_contract_together_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["validate", str(tmp_path), "--contract", "c.yaml", "--profile", "p.json"])
    assert stopped.value.code != 0
    assert "--contract" in capsys.readouterr().err


def test_a_contract_without_a_profile_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["validate", "--contract", "c.yaml"])
    assert stopped.value.code != 0
    assert "--profile" in capsys.readouterr().err


def test_neither_a_bundle_nor_a_contract_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["validate"])
    assert stopped.value.code != 0
    assert "give a bundle directory, or --contract and --profile" in capsys.readouterr().err
