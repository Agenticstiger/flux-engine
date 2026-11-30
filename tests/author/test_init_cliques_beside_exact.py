# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Noisy cliques beside exact statistics: a ``P1`` profile that carries an account.

A gym's members. The profile is exact, under a minimum-cell rule that withholds small counts, and
it carries a ``privacy`` block and two noisy cliques, ``(plan, class_type)`` and
``(class_type, slot)``, beside its exact statistics (PROFILE-SPEC section 5a). Pinned, through
``init``, ``run`` and ``verify``:

* **The grade is ``P1``.** The exact statistics carry no guarantee, so the account does not lift
  the profile to a private grade, and no statistic is below the minimum.
* **Both cliques are read.** The ledger marks each used with its noise, and the columns they
  hold are drawn from them: ``plan``, then ``class_type`` given ``plan``, then ``slot`` given
  ``class_type``. The noisy row of the ``pro`` plan adds up to below zero, so ``pro`` is drawn
  for no member.
* **A column outside the cliques keeps its exact statistic.** ``age`` is drawn from its own bins.
  Its exact statistic grouped by ``plan`` is left unused, and the ledger says why: a clique draws
  ``plan``, so no column outside the clique is drawn given it.
* **The run verifies.** ``class_type`` grouped by ``plan`` is scored against the exact statistic,
  which withholds the ``pro`` plan. The run holds no member of it, and a group the profile
  withheld is left out of the comparison whether or not the run holds it, so the plans the
  profile published are compared and every declared property is within its margin.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from flux_engine.stages.run import run
from tests.bundles import init_from_texts

pytestmark = pytest.mark.integration

NAMESPACE = "com.agentics.flux/1"
SCHEMA = "https://agenticstiger.github.io/flux/engine/spec/profile/1-4-0/FluxProfile.json"
NAMES = ("gym.fluid.yaml", "gym.profile.json")

CONTRACT = """\
fluidVersion: "0.7.7"
kind: DataProduct
id: gym.members
name: Gym members
metadata:
  owner:
    team: gym-team
exposes:
  - exposeId: member
    kind: table
    binding:
      platform: local
      format: parquet
      location: { path: ./out/member.parquet }
    contract:
      schema:
        - { name: member_id, type: INT, required: true }
        - { name: plan, type: "enum('basic','plus','pro')", required: true }
        - { name: class_type, type: "enum('cycle','swim','yoga')", required: true }
        - { name: slot, type: "enum('evening','morning')", required: true }
        - { name: age, type: INT, required: true }
    semantics:
      entities:
        - { name: member, type: primary, expr: member_id }
"""

RULE = "acro"
SAMPLE = {"min": 1000, "max": 1000}
AGE_BINS = ["16", "30", "45", "60", "90"]
NOISE = {"mechanism": "discreteGaussian", "scale": "2.24", "privacyLoss": {"rho": "0.1"}}


def _levels(levels: List[str], counts: List[Any], status: List[str]) -> Dict[str, Any]:
    """An exact one-way level histogram over 1000 members, a withheld cell's count left out."""
    return {
        "definition": "levelHistogram/1",
        "sampleSize": SAMPLE,
        "disclosure": RULE,
        "levels": levels,
        "groups": [
            {"group": "", "k": 1000, "levelCounts": counts, "cellStatus": status, "status": "F"}
        ],
    }


def _age_by_plan() -> Dict[str, Any]:
    """``age`` grouped by ``plan``: two groups published, the ``pro`` plan withheld."""
    return {
        "definition": "marginalHistogram/1",
        "groupBy": "plan",
        "bins": AGE_BINS,
        "sampleSize": SAMPLE,
        "disclosure": RULE,
        "groups": [
            {"group": "basic", "k": 600, "binCounts": [180, 210, 150, 60], "status": "F"},
            {"group": "plus", "k": 395, "binCounts": [120, 140, 95, 40], "status": "F"},
            {"group": "pro", "status": "C"},
        ],
    }


def _class_by_plan() -> Dict[str, Any]:
    """``class_type`` grouped by ``plan``: two groups published, the ``pro`` plan withheld."""
    return {
        "definition": "levelHistogram/1",
        "groupBy": "plan",
        "sampleSize": SAMPLE,
        "disclosure": RULE,
        "levels": ["cycle", "swim", "yoga"],
        "groups": [
            {"group": "basic", "k": 600, "levelCounts": [200, 150, 250], "status": "F"},
            {"group": "plus", "k": 395, "levelCounts": [100, 100, 195], "status": "F"},
            {"group": "pro", "status": "C"},
        ],
    }


def _profile() -> Dict[str, Any]:
    return {
        "_producer": "https://example.invalid/profiler",
        "_schemaURL": SCHEMA,
        "encoding": {"fractionalBits": 16, "rounding": "floor"},
        "disclosureRules": {RULE: {"minimumCell": 10, "roundingBase": 5, "zerosDisclosive": True}},
        "privacy": {
            "measure": "zeroConcentratedDP",
            "privacyLoss": {"rho": "0.2"},
            "privacyUnit": {"expose": "member"},
            "publicStructure": True,
        },
        "tables": {
            "member": {
                "rowCount": 1000,
                "columns": {
                    "member_id": {"domain": "number"},
                    "plan": {
                        "domain": "category",
                        "statistics": [
                            _levels(["basic", "plus", "pro"], [600, 395, None], ["F", "F", "C"])
                        ],
                    },
                    "class_type": {
                        "domain": "category",
                        "statistics": [
                            _levels(["cycle", "swim", "yoga"], [300, 250, 450], ["F", "F", "F"]),
                            _class_by_plan(),
                        ],
                    },
                    "slot": {
                        "domain": "category",
                        "statistics": [_levels(["evening", "morning"], [550, 450], ["F", "F"])],
                    },
                    "age": {
                        "domain": "number",
                        "statistics": [
                            {
                                "definition": "marginalHistogram/1",
                                "bins": AGE_BINS,
                                "sampleSize": SAMPLE,
                                "disclosure": RULE,
                                "groups": [
                                    {
                                        "group": "",
                                        "k": 1000,
                                        "binCounts": [300, 350, 250, 100],
                                        "status": "F",
                                    }
                                ],
                            },
                            _age_by_plan(),
                        ],
                    },
                },
                "cliques": [
                    {
                        "definition": "cliqueMarginal/1",
                        "columns": ["plan", "class_type"],
                        "levels": [["basic", "plus", "pro"], ["cycle", "swim", "yoga"]],
                        # (plan, class_type) row-major; the noisy row of pro adds up to below zero.
                        "noisyCounts": [
                            "200.5", "150", "249.5",
                            "99", "100.25", "195.75",
                            "-2", "1", "0.5",
                        ],  # fmt: skip
                        "noise": copy.deepcopy(NOISE),
                    },
                    {
                        "definition": "cliqueMarginal/1",
                        "columns": ["class_type", "slot"],
                        "levels": [["cycle", "swim", "yoga"], ["evening", "morning"]],
                        # Consistent with the first on class_type: 297.5, 251.25 and 445.75.
                        "noisyCounts": ["120", "177.5", "160", "91.25", "270", "175.75"],
                        "noise": copy.deepcopy(NOISE),
                    },
                ],
                "cliqueSelection": {
                    "method": "fixed",
                    "producer": "https://example.invalid/profiler",
                    "published": "measured",
                },
            }
        },
    }


def _init(tmp_path: Path) -> Any:
    return init_from_texts(tmp_path, CONTRACT, _profile(), NAMES)


def _fidelity(tmp_path: Path) -> Dict[str, Any]:
    text = (tmp_path / "bundle" / "simulation.flux.yml").read_text(encoding="utf-8")
    block = yaml.safe_load(text)["extensions"][NAMESPACE]
    fidelity: Dict[str, Any] = block["emits"]["member"]["fidelity"]
    return fidelity


def _ledger(result: Any) -> Dict[str, Dict[str, Any]]:
    return {entry["pointer"]: entry for entry in result.artifacts["ledger"]["statistics"]}


def test_the_profile_is_graded_p1_and_both_cliques_are_used(tmp_path: Path) -> None:
    result = _init(tmp_path)
    assert result.exit_code == 0, result.stderr
    assert result.artifacts["grade"] == {"grade": "P1", "belowMinimum": []}
    ledger = _ledger(result)
    for index in (0, 1):
        clique = ledger[f"/tables/member/cliques/{index}"]
        assert clique["state"] == "used"
        assert clique["definition"] == "cliqueMarginal/1"
        assert clique["noise"] == {
            "mechanism": "discreteGaussian",
            "scale": "2.24",
            "variance": "5.0176",
        }


def test_the_clique_columns_are_drawn_from_the_cliques(tmp_path: Path) -> None:
    assert _init(tmp_path).exit_code == 0
    columns = _fidelity(tmp_path)["columns"]
    # Both cliques have two columns, so the root is the first by name, (class_type, plan); it
    # introduces plan and class_type in declared order, and the other adds slot given class_type.
    assert "given" not in columns["plan"]
    assert columns["plan"]["levels"]["pro"] == "0"
    assert columns["class_type"]["given"] == "plan"
    assert columns["slot"]["given"] == "class_type"
    # P(slot | class_type = cycle) is the row (120, 177.5) of the second clique, normalised.
    row = columns["slot"]["levelWeightsGiven"]["cycle"]
    assert float(row["evening"]) == pytest.approx(120 / 297.5, abs=1e-9)


def test_a_column_outside_the_cliques_keeps_its_exact_statistic(tmp_path: Path) -> None:
    result = _init(tmp_path)
    age = _fidelity(tmp_path)["columns"]["age"]
    assert "given" not in age
    assert age["bins"] == AGE_BINS
    assert age["binWeights"] == ["300", "350", "250", "100"]
    unused = _ledger(result)["/tables/member/columns/age/statistics/1"]
    assert unused["state"] == "unused"
    assert unused["note"] == "a clique draws plan, so no column is drawn given it"


def test_the_run_verifies_with_a_withheld_group_it_holds_no_record_of(tmp_path: Path) -> None:
    assert _init(tmp_path).exit_code == 0
    properties = _fidelity(tmp_path)["properties"]
    assert {"property": "levelHistogram", "column": "class_type", "groupBy": "plan"} in [
        {key: value for key, value in entry.items() if key != "tolerance"} for entry in properties
    ]
    outcome = run(
        tmp_path / "bundle",
        state_dir=tmp_path / "state",
        profile=tmp_path / NAMES[1],
        verify=True,
    )
    assert outcome.success, outcome.stdout + outcome.stderr
    assert "FLX-5005" not in outcome.stdout, outcome.stdout
    assert "8 of 8 declared properties within the margin" in outcome.stdout, outcome.stdout
    emitted = next((tmp_path / "state").glob("runs/*/emits/member.ndjson"))
    plans = {json.loads(line)[1] for line in emitted.read_text(encoding="utf-8").splitlines()}
    assert plans == {"basic", "plus"}
