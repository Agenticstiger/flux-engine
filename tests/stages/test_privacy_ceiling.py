# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run's privacy ledger is held to its records' budget (``FLX-4010``), and a run meets a floor of
P3 or P4 only when that ledger is complete (``FLX-4005``).

The ceiling is the smaller of epsilon 10 and rho 1, at delta ``1e-9`` when no release publishes the
number of units, or the bundle's own ``privacy.maximumLoss``, which may only tighten it
(``FLX-3105``). The ledger is built from the pinned profile's noisy parts, never from the loss it
states; a release that states more than the budget is refused from its stated loss alone.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import pytest

from flux_engine.cli._init import run_init
from flux_engine.core.errors import FluxError
from flux_engine.stages.plan import plan
from tests.bundles import edit_simulation as _edit

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "private-telco"
NAMESPACE = "com.agentics.flux/1"


def _contract(label: str) -> str:
    text = (FIXTURE / "telco.fluid.yaml").read_text(encoding="utf-8")
    column = "- { name: tier, type: \"enum('gold','silver')\", required: true }"
    assert column in text
    return text.replace(column, column.replace(" }", f", sensitivity: {label} }}"))


def _bundle(
    tmp_path: Path,
    label: str = "pii",
    *,
    change: Optional[Callable[[Dict[str, Any]], None]] = None,
    privacy: Optional[Any] = None,
) -> Path:
    profile: Dict[str, Any] = json.loads((FIXTURE / "telco.profile.json").read_text("utf-8"))
    if change is not None:
        change(profile)
    (tmp_path / "telco.fluid.yaml").write_text(_contract(label), encoding="utf-8")
    (tmp_path / "telco.profile.json").write_text(json.dumps(profile), encoding="utf-8")
    result = run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "telco.fluid.yaml"),
        profile=str(tmp_path / "telco.profile.json"),
    )
    assert result.exit_code == 0, result.stderr
    if privacy is not None:
        _edit(tmp_path / "bundle", lambda d: d["extensions"][NAMESPACE].update(privacy=privacy))
    return tmp_path / "bundle"


def _planned(bundle: Path, tmp_path: Path) -> Any:
    return plan(bundle, state_dir=tmp_path / "state", profile=tmp_path / "telco.profile.json")


def _loud(profile: Dict[str, Any]) -> None:
    """Little noise on each clique: rho 2 each, inside a stated total of rho 5."""
    profile["privacy"]["privacyLoss"] = {"rho": "5"}
    for clique in profile["tables"]["subscriber"]["cliques"]:
        clique["noise"]["scale"] = "0.5"
        clique["noise"]["privacyLoss"] = {"rho": "2"}


def test_a_profile_within_the_built_in_ceiling_meets_a_pii_floor(tmp_path: Path) -> None:
    outcome = _planned(_bundle(tmp_path), tmp_path)
    assert outcome.exit_code == 0, outcome.stderr


@pytest.mark.parametrize("label", ["pii", "none"])
def test_a_profile_past_the_budget_is_never_planned(tmp_path: Path, label: str) -> None:
    outcome = _planned(_bundle(tmp_path, label, change=_loud), tmp_path)
    assert outcome.exit_code != 0
    assert outcome.error_code == "FLX-4010", outcome.stderr
    assert "the pinned profile states rho 5" in outcome.stderr
    assert not list((tmp_path / "state").glob("runs/*"))


@pytest.mark.parametrize("label", ["pii", "none"])
def test_a_pinned_profile_past_the_budget_is_refused_by_the_gate(
    tmp_path: Path, label: str
) -> None:
    bundle = _bundle(tmp_path, label)
    loud: Dict[str, Any] = json.loads((tmp_path / "telco.profile.json").read_text("utf-8"))
    _loud(loud)
    (tmp_path / "telco.profile.json").write_text(json.dumps(loud), encoding="utf-8")
    with pytest.raises(FluxError) as caught:
        _gate(bundle, tmp_path)
    assert caught.value.code.code == "FLX-4010"
    assert "the pinned profile states rho 5" in str(caught.value)


@pytest.mark.parametrize("label", ["pii", "none"])
def test_a_bundle_ceiling_tightens_the_built_in_one(tmp_path: Path, label: str) -> None:
    privacy = {"maximumLoss": {"epsilon": "0.5", "delta": "1e-10"}}
    outcome = _planned(_bundle(tmp_path, label, privacy=privacy), tmp_path)
    assert outcome.error_code == "FLX-4010", outcome.stderr
    assert "the bundle's maximumLoss" in outcome.stderr
    assert not list((tmp_path / "state").glob("runs/*"))


@pytest.mark.parametrize(
    "maximum",
    [
        {"epsilon": "11", "delta": "1e-10"},
        {"epsilon": "1", "delta": "0.5"},
        {"epsilon": "9.6", "delta": "1e-9"},
    ],
)
def test_a_bundle_ceiling_that_loosens_is_refused(tmp_path: Path, maximum: Dict[str, str]) -> None:
    outcome = _planned(_bundle(tmp_path, privacy={"maximumLoss": maximum}), tmp_path)
    assert outcome.error_code == "FLX-3105", outcome.stderr


def test_a_bundle_ceiling_beside_a_raised_floor_is_read(tmp_path: Path) -> None:
    privacy = {
        "minimumGrade": {"confidential": "P3"},
        "maximumLoss": {"epsilon": "7", "delta": "1e-10"},
    }
    outcome = _planned(_bundle(tmp_path, "confidential", privacy=privacy), tmp_path)
    assert outcome.exit_code == 0, outcome.stderr


def _generator(**ledger: Any) -> Dict[str, Any]:
    account: Dict[str, Any] = {
        "unit": "one subscriber with all of their records",
        "accounting": "a Renyi accountant over the training steps",
        "rho": "0.5",
    }
    account.update(ledger)
    return {
        "subscriber": {
            "plugin": "learned",
            "distribution": "my-package",
            "version": "1.2.0",
            "grade": "P4",
            "privacy": account,
            "model": {"digest": "sha256:" + "ab" * 32},
            "reproducibility": "environment",
        }
    }


def _with_generator(bundle: Path, block: Dict[str, Any]) -> Path:
    _edit(bundle, lambda d: d["extensions"][NAMESPACE].update(generators=block))
    return bundle


def _gate(bundle: Path, tmp_path: Path) -> Any:
    """The ceiling gate as plan calls it, without running the declared plugin."""
    from flux_engine.runtime import resolve_cast
    from flux_engine.seam.resolve import load_bundle, resolve_all_emits
    from flux_engine.stages._grades import require_within_ceiling

    loaded = load_bundle(bundle)
    cast = resolve_cast(loaded.flux_documents, simulation_id=None)
    emits = resolve_all_emits(loaded, simulation_id=cast.simulation_id)
    profile = json.loads((tmp_path / "telco.profile.json").read_text("utf-8"))
    return require_within_ceiling(
        emits, cast.simulation, profile, "sha256:" + "cd" * 32, where=cast.simulation_id
    )


def test_a_generator_with_no_event_enters_no_total_and_meets_no_pii_floor(tmp_path: Path) -> None:
    bundle = _with_generator(_bundle(tmp_path), _generator())
    with pytest.raises(FluxError) as caught:
        _gate(bundle, tmp_path)
    assert caught.value.code.code == "FLX-4005"
    assert "no event the engine can recompute" in str(caught.value)


def test_a_generator_event_joins_the_pinned_profile_and_the_total_is_held(tmp_path: Path) -> None:
    unit = {"expose": "subscriber"}
    within = _generator(event={"class_name": "ZCDpEvent", "rho": "0.5"}, privacyUnit=unit)
    (ledger,) = _gate(_with_generator(_bundle(tmp_path), within), tmp_path)
    assert len(ledger.total.applied) == 2
    above = _generator(event={"class_name": "ZCDpEvent", "rho": "3"}, privacyUnit=unit, rho="3")
    second = tmp_path / "second"
    second.mkdir()
    with pytest.raises(FluxError) as caught:
        _gate(_with_generator(_bundle(second), above), second)
    assert caught.value.code.code == "FLX-4010"
    assert "spend rho" in str(caught.value)
    assert "the budget of these records is rho 1" in str(caught.value)


def test_a_generator_past_the_budget_is_refused_with_no_floor(tmp_path: Path) -> None:
    unit = {"expose": "subscriber"}
    above = _generator(event={"class_name": "ZCDpEvent", "rho": "3"}, privacyUnit=unit, rho="3")
    with pytest.raises(FluxError) as caught:
        _gate(_with_generator(_bundle(tmp_path, "none"), above), tmp_path)
    assert caught.value.code.code == "FLX-4010"


def test_a_shipped_run_states_its_ledger_in_its_evidence(tmp_path: Path) -> None:
    from flux_engine.stages.apply import apply
    from flux_engine.stages.ship import ship

    bundle = _bundle(tmp_path)
    state = tmp_path / "state"
    planned = _planned(bundle, tmp_path)
    run_id = planned.artifacts["run_id"]
    committed = apply(bundle, run_id=run_id, state_dir=state)
    assert committed.artifacts.get("committed_from_stage") is True, committed.stderr
    shipped = ship(
        bundle,
        run_id=run_id,
        out_dir=tmp_path / "out",
        state_dir=state,
        profile=tmp_path / "telco.profile.json",
    )
    assert shipped.exit_code == 0, shipped.stderr
    text = (state / "runs" / run_id / "EVIDENCE.md").read_text(encoding="utf-8")
    assert "Privacy ledger (flux-ledger/1)" in text
    assert "ComposedDpEvent of 2 parts (2 x GaussianDpEvent (noise_multiplier 2.24))" in text
    assert "recomputed from its parameters" in text
    assert text.index("Privacy ledger") < text.index("| `subscriber` | `tier` |")


def test_a_generator_the_ledger_cannot_compose_is_refused_with_no_floor(tmp_path: Path) -> None:
    # A unit off the profile's chain: the ledger refuses it, and with no floor that refusal stands
    # rather than leaving every other release of the records unchecked.
    off = _generator(
        event={"class_name": "ZCDpEvent", "rho": "0.1"}, privacyUnit={"expose": "plan"}, rho="0.1"
    )
    with pytest.raises(FluxError) as caught:
        _gate(_with_generator(_bundle(tmp_path, "none"), off), tmp_path)
    assert caught.value.code.code == "FLX-4007", str(caught.value)


def test_a_partial_profile_counts_toward_the_budget_with_no_floor(tmp_path: Path) -> None:
    # Not P3, so the pinned profile is entered as partial; its noise still spends the budget.
    near = _generator(
        event={"class_name": "ZCDpEvent", "rho": "0.9"}, privacyUnit={"expose": "subscriber"}
    )
    bundle = _bundle(tmp_path, "none", change=lambda p: p["privacy"].update(publicStructure=False))
    with pytest.raises(FluxError) as caught:
        _gate(_with_generator(bundle, near), tmp_path)
    assert caught.value.code.code == "FLX-4010", str(caught.value)
    assert "spend rho" in str(caught.value)
