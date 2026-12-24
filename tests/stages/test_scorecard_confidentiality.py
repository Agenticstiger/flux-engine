# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The scorecard names the tier of the pinned profile and how far a scaled column was moved (format 1-8-0).

``verify`` and ``ship`` form the member with one function, so they write the same bytes. It is there
for a coarse or distorted profile only, names no column that no file of the run holds, holds no count
and scores nothing: every other scorecard keeps its format number and its bytes.
"""

from __future__ import annotations

import json
import tarfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest
from jsonschema import Draft202012Validator

from flux_engine.cli._init import run_init
from flux_engine.concordance.scorecard import SCHEMA_URL_1_8_0, SCORECARD_FILE
from flux_engine.stages._confidentiality import (
    CONFIDENTIALITY_PLAN_KEY,
    confidentiality_document,
    scorecard_confidentiality,
)
from flux_engine.stages.run import run
from flux_engine.stages.verify import verify
from flux_stats.profile import parse_profile
from tests.author.test_init_names_profile_tier import (
    _both,
    _coarse,
    _distorted,
    _full,
    _none,
    _only_perturbed,
)
from tests.sinks._confidential import CONTRACT, contract_without_club, profile_document

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"
AMOUNT = {"exposeId": "dues", "column": "amount", "band": "5andOver"}

Shape = Callable[[Dict[str, Any]], None]


def _schema(version: str) -> Any:
    return json.loads((SPEC / f"scorecard-{version}.schema.json").read_text("utf-8"))


def _verified(root: Path, shape: Shape, contract: Optional[str] = None) -> Dict[str, Any]:
    """A run of the gym bundle ``init`` writes from the reshaped profile, verified against it."""
    document = profile_document(block=True)
    shape(document)
    root.mkdir(parents=True, exist_ok=True)
    (root / "gym.fluid.yml").write_text(contract or CONTRACT.read_text("utf-8"), "utf-8")
    profile = root / "plans.profile.json"
    profile.write_text(json.dumps(document), "utf-8")
    written = run_init(
        str(root / "bundle"), contract=str(root / "gym.fluid.yml"), profile=str(profile)
    )
    assert written.exit_code == 0, written.stderr
    done = run(root / "bundle", state_dir=root / "state", profile=profile)
    assert done.success, done.stderr
    run_id = str(done.artifacts["plan"]["run_id"])
    result = verify(root / "bundle", run_id=run_id, state_dir=root / "state", profile=profile)
    assert result.success, result.stderr
    path = root / "state" / "runs" / run_id / SCORECARD_FILE
    return {"bytes": path.read_bytes(), "run_id": run_id, "profile": profile, "root": root}


@pytest.mark.integration
@pytest.mark.parametrize(
    ("shape", "member"),
    [
        (_coarse, {"tier": ["coarse"]}),
        (_only_perturbed, {"tier": ["distorted"]}),
        (_distorted, {"tier": ["distorted"], "distortion": [AMOUNT]}),
        (_both, {"tier": ["coarse", "distorted"], "distortion": [AMOUNT]}),
    ],
    ids=["coarse", "only-perturbed", "distorted", "coarse-and-distorted"],
)
def test_the_scorecard_names_the_tier_and_the_widest_band_of_each_scaled_column(
    tmp_path: Path, shape: Shape, member: Dict[str, Any]
) -> None:
    card = json.loads(_verified(tmp_path, shape)["bytes"])
    assert card["confidentiality"] == member
    assert card["_schemaURL"] == SCHEMA_URL_1_8_0
    Draft202012Validator(_schema("1-8")).validate(card)


@pytest.mark.integration
@pytest.mark.parametrize("shape", [_full, _none], ids=["full", "none"])
def test_every_other_scorecard_has_no_member_and_keeps_its_format(
    tmp_path: Path, shape: Shape, monkeypatch: pytest.MonkeyPatch
) -> None:
    import flux_engine.stages._confidentiality as confidentiality

    found = _verified(tmp_path / "now", shape)
    card = json.loads(found["bytes"])
    assert "confidentiality" not in card and card["_schemaURL"] != SCHEMA_URL_1_8_0
    # As an engine without the member forms it: the same bytes.
    monkeypatch.setattr(confidentiality, "scorecard_confidentiality", lambda *_: None)
    assert _verified(tmp_path / "before", shape)["bytes"] == found["bytes"]


@pytest.mark.integration
def test_the_member_changes_no_score(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import flux_engine.stages._confidentiality as confidentiality

    held = json.loads(_verified(tmp_path / "now", _both)["bytes"])
    monkeypatch.setattr(confidentiality, "scorecard_confidentiality", lambda *_: None)
    before = json.loads(_verified(tmp_path / "before", _both)["bytes"])
    assert before["_schemaURL"] != held["_schemaURL"]
    del held["confidentiality"], held["_schemaURL"], before["_schemaURL"]
    assert held == before


@pytest.mark.integration
def test_ship_packs_the_bytes_verify_leaves(tmp_path: Path) -> None:
    from flux_engine.stages.ship import ship

    found = _verified(tmp_path, _both)
    shipped = ship(
        tmp_path / "bundle",
        run_id=found["run_id"],
        out_dir=tmp_path / "out",
        state_dir=tmp_path / "state",
        profile=found["profile"],
    )
    assert shipped.success, shipped.stderr
    with tarfile.open(Path(shipped.artifacts["archive"])) as packed:
        name = next(n for n in packed.getnames() if n.endswith(f"/run/{SCORECARD_FILE}"))
        member = packed.extractfile(name)
        assert member is not None and member.read() == found["bytes"]


def _member(written: Dict[str, List[str]], exposes: List[str]) -> Any:
    """The member for the example profile, a plan that writes *written* and a run that wrote *exposes*."""
    document = profile_document(block=True)
    profile = parse_profile(document)
    plan = {CONFIDENTIALITY_PLAN_KEY: confidentiality_document(profile, written)}
    return scorecard_confidentiality(plan, profile, exposes)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("written", "exposes"),
    [
        ({"dues": ["club", "paid_on"]}, ["dues"]),  # the column is hidden, or not in the contract
        ({"dues": ["amount", "club"]}, []),  # the table is hidden: the run wrote no rows of it
        ({"dues": ["amount"]}, ["another"]),
        ({}, ["dues"]),
    ],
)
def test_a_column_no_file_holds_is_named_nowhere_and_counted_nowhere(
    written: Dict[str, List[str]], exposes: List[str]
) -> None:
    member = _member(written, exposes)
    assert member == {"tier": ["coarse", "distorted"]}


@pytest.mark.unit
def test_a_written_column_is_named_with_its_band() -> None:
    assert _member({"dues": ["amount"]}, ["dues"])["distortion"] == [AMOUNT]


@pytest.mark.unit
@pytest.mark.parametrize("held", [None, "text", ["a list"]])
def test_a_plan_recorded_without_the_block_gives_no_member(held: Any) -> None:
    profile = parse_profile(profile_document(block=True))
    plan = {} if held is None else {CONFIDENTIALITY_PLAN_KEY: held}
    assert scorecard_confidentiality(plan, profile, ["dues"]) is None


@pytest.mark.integration
def test_a_column_the_contract_leaves_out_is_not_in_the_scorecard(tmp_path: Path) -> None:
    found = _verified(tmp_path, _both, contract=contract_without_club())
    member = json.loads(found["bytes"])["confidentiality"]
    assert "club" not in json.dumps(member) and member["distortion"] == [AMOUNT]


@pytest.mark.unit
def test_the_example_of_format_1_8_0_validates_and_the_format_before_refuses_it() -> None:
    text = (SPEC / "scorecard-1-8-example.json").read_text("utf-8")
    example = json.loads(text)
    assert text == json.dumps(example, indent=2, sort_keys=True) + "\n"
    Draft202012Validator.check_schema(_schema("1-8"))
    validator = Draft202012Validator(_schema("1-8"))
    validator.validate(example)
    assert list(Draft202012Validator(_schema("1-7")).iter_errors(example))
    for broken in (
        {"tier": ["full"]},
        {"tier": ["distorted", "coarse"]},
        {"tier": ["distorted"], "distortion": []},
        {"tier": ["distorted"], "distortion": [{**AMOUNT, "band": "under1"}]},
        {"tier": ["distorted"], "distortion": [{**AMOUNT, "statistics": 7}]},
        {"distortion": [AMOUNT]},
    ):
        assert list(validator.iter_errors({**example, "confidentiality": broken})), broken
    del example["confidentiality"]
    assert list(validator.iter_errors(example))
