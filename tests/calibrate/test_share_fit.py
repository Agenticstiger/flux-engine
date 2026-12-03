# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A fit over one share of a shape runs, and a fit needs only one published rate.

* **One share of a list of shares.** Every candidate the fit counts holds the list summing to 1, so the
  kernel does not refuse it (``FLX-7101``); see :mod:`tests.calibrate.test_shares` for the rule.
* **One published rate** is enough to fit: the fixture's profile states one rate for the calibration
  queries, and the fit runs and moves its value.
"""

from __future__ import annotations

import importlib
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from tests.pyarrow_gate import pyarrow_or_skip

pyarrow_or_skip()
pytest.importorskip("sqlglot")
pytest.importorskip("duckdb")
pytest.importorskip("cma")

from flux_engine.calibrate import fit as fit_module  # noqa: E402
from flux_engine.calibrate.fit import FitRequest, fit_ceilings, run_fit  # noqa: E402
from flux_engine.calibrate.parameters import exact_text  # noqa: E402
from flux_engine.core.errors import FluxError  # noqa: E402
from tests.calibrate._fit_bundle import NAMESPACE, SIMULATION  # noqa: E402
from tests.calibrate.test_fit import HELD_OUT, PROFILE, copy_bundle, fitted  # noqa: E402,F401

AMOUNT = "/extensions/com.agentics.flux~11/emits/subscriptions/fidelity/columns/amount/binWeights/1"


def _move_a_share(namespace: Dict[str, Any]) -> None:
    namespace["consumers"]["calibration"]["parameters"] = [
        {"document": SIMULATION, "pointer": AMOUNT, "min": "0", "max": "0.5", "step": "0.1"}
    ]
    namespace["consumers"]["calibration"]["evaluations"] = 6


@pytest.mark.integration
def test_a_fit_that_moves_one_share_of_a_shape_counts_only_candidates_that_sum_to_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_stage = importlib.import_module("flux_engine.stages.run")
    original = run_stage.run_on_common_draws
    seen: List[List[Any]] = []

    def spy(bundle: Path, *args: Any, **kwargs: Any) -> Any:
        document = yaml.safe_load((Path(bundle) / SIMULATION).read_text(encoding="utf-8"))
        columns = document["extensions"][NAMESPACE]["emits"]["subscriptions"]["fidelity"]["columns"]
        seen.append([Fraction(str(item)) for item in columns["amount"]["binWeights"]])
        return original(bundle, *args, **kwargs)

    monkeypatch.setattr(run_stage, "run_on_common_draws", spy)
    bundle = copy_bundle(tmp_path, _move_a_share)
    try:
        run_fit(
            FitRequest(
                bundle, PROFILE, tmp_path / "calibrated", HELD_OUT, state_dir=tmp_path / "state"
            )
        )
    except FluxError as error:
        assert error.code.code != "FLX-7101", str(error)
    assert len(seen) >= 2
    assert all(sum(weights) == 1 for weights in seen)
    assert any(weights[1] > 0 for weights in seen)


@pytest.mark.integration
def test_a_profile_that_states_one_rate_is_fitted(
    fitted: Dict[str, Any], tmp_path: Path  # noqa: F811
) -> None:
    prepared = fit_module._prepare(
        FitRequest(copy_bundle(tmp_path), PROFILE, tmp_path / "calibrated", HELD_OUT),
        fit_ceilings(None, None, None),
    )
    assert len(prepared.stated) == 1
    outcome = fitted["outcomes"][0]
    assert outcome.operations and outcome.result.evaluations >= 1


def _a_query_that_reads_the_share(namespace: Dict[str, Any]) -> None:
    """The calibration query counts the amounts in the second bin, so the share of that bin moves its rate."""
    _move_a_share(namespace)
    namespace["consumers"]["queries"][0]["sql"] = (
        "SELECT * FROM prod.analytics.subscriptions "
        "WHERE sub_plan = 'premium' AND renewed AND amount > 75"
    )
    namespace["consumers"]["calibration"]["heldOutTolerance"] = "0.1"


@pytest.mark.integration
def test_a_fit_that_moves_a_share_writes_a_calibrated_bundle_with_the_list_summing_to_one(
    tmp_path: Path,
) -> None:
    bundle = copy_bundle(tmp_path, _a_query_that_reads_the_share)
    outcome = run_fit(
        FitRequest(bundle, PROFILE, tmp_path / "calibrated", HELD_OUT, state_dir=tmp_path / "state")
    )
    assert outcome.bundle is not None, outcome.gate
    pointers = {operation.path.rsplit("/", 1)[1]: operation for operation in outcome.operations}
    assert set(pointers) == {"0", "1"}  # the moved share and the one rescaled beside it
    written = yaml.safe_load((outcome.bundle.path / SIMULATION).read_text(encoding="utf-8"))
    columns = written["extensions"][NAMESPACE]["emits"]["subscriptions"]["fidelity"]["columns"]
    weights = [Fraction(str(item)) for item in columns["amount"]["binWeights"]]
    assert weights[1] > 0 and sum(weights) == 1
    assert [exact_text(weight) for weight in weights] == [
        pointers["0"].value,
        pointers["1"].value,
    ]
    patch = yaml.safe_load(outcome.patch_path.read_text(encoding="utf-8"))
    assert {operation["path"] for operation in patch["operations"]} == {
        operation.path for operation in outcome.operations
    }
    calibrated = [
        entry["pointer"]
        for entry in written["extensions"][NAMESPACE]["parameters"]
        if entry["source"] == "calibrated"
    ]
    assert {pointer.rsplit("/", 1)[1] for pointer in calibrated} == {"0", "1"}


def _a_share_beside_one_the_profile_states(namespace: Dict[str, Any]) -> None:
    _move_a_share(namespace)
    entry = next(
        item
        for item in namespace["parameters"]
        if item["pointer"].endswith("/columns/amount/binWeights/0")
    )
    entry.pop("reason")
    entry["source"] = "profile"
    entry["statistic"] = {
        "pointer": "/tables/subscriptions/columns/amount/metrics/min",
        "definition": "min/1",
    }


@pytest.mark.integration
def test_a_share_whose_neighbour_the_profile_states_is_refused_before_any_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_stage = importlib.import_module("flux_engine.stages.run")

    def never(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("an evaluation ran")

    monkeypatch.setattr(run_stage, "run_on_common_draws", never)
    bundle = copy_bundle(tmp_path, _a_share_beside_one_the_profile_states)
    with pytest.raises(FluxError) as error:
        run_fit(
            FitRequest(
                bundle, PROFILE, tmp_path / "calibrated", HELD_OUT, state_dir=tmp_path / "state"
            )
        )
    assert error.value.code.code == "FLX-3705"
    assert "binWeights" in str(error.value) and "profile" in str(error.value)
