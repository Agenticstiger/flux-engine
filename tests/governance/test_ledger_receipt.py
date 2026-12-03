# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run's privacy receipt: written beside its plan, named by it, and read back to the same ledger."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.governance import ledger as L
from flux_engine.governance.ledger_ceiling import built_in_ceiling
from flux_engine.governance.ledger_receipt import (
    event_document,
    ledger_document,
    mechanisms_of,
    receipt_digest,
    receipt_document,
)
from flux_engine.governance.ledger_wiring import RunLedger

UNIT = L.Unit("member", ("loan",))
GAUSS = L.GaussianDpEvent(Decimal("2.24"))

EVENTS = [
    L.ZCDpEvent(Decimal("0.125")),
    GAUSS,
    L.DiscreteGaussianDpEvent(Decimal("3.5"), Decimal("2")),
    L.LaplaceDpEvent(Decimal("10")),
    L.EpsilonDeltaDpEvent(Decimal("0.1"), Decimal("0.0000000001")),
    L.PoissonSampledDpEvent(Decimal("0.01"), GAUSS),
    L.SelfComposedDpEvent(GAUSS, 12),
    L.ComposedDpEvent((GAUSS, L.ZCDpEvent(Decimal("0.01")))),
]


@pytest.mark.parametrize("event", EVENTS, ids=lambda event: type(event).__name__)
def test_an_event_is_written_as_the_ledger_reads_it(event: L.Event) -> None:
    written = event_document(event)
    assert json.loads(json.dumps(written)) == written
    assert L.parse_event(written) == event


def test_the_mechanisms_are_named_once_in_name_order() -> None:
    assert mechanisms_of(L.ComposedDpEvent(tuple(EVENTS[:4]))) == [
        "discreteGaussian",
        "gaussian",
        "laplace",
    ]
    assert mechanisms_of(L.ZCDpEvent(Decimal("0.5"))) == []


def _ledger(*entries: L.Entry, delta: str = "1e-9") -> RunLedger:
    total = L.compose(entries, delta, UNIT)
    return RunLedger(None, total, (), (), tuple(entries), UNIT)


def _entry(release: str, event: L.Event, **rest: Any) -> L.Entry:
    return L.Entry("sha256:" + release * 64, event, rest.pop("covers", "full"), UNIT, **rest)


def test_a_reader_recomputes_the_total_from_the_receipt_alone() -> None:
    ledger = _ledger(
        _entry("a", L.ComposedDpEvent((GAUSS, GAUSS))),
        _entry("b", L.ZCDpEvent(Decimal("0.2"))),
        _entry("c", L.ZCDpEvent(Decimal("3")), covers="partial", leaves_out=("a row count",)),
    )
    written = receipt_document([ledger], built_in_ceiling(None))
    assert written is not None
    (item,) = written["ledgers"]
    block = item["ledger"]
    assert block["version"] == "flux-ledger/1"
    assert block["complete"] is False
    assert block["unit"] == {"expose": "member", "relationships": ["loan"]}
    entries = [
        L.Entry(
            entry["release"],
            L.parse_event(entry["event"]),
            entry["covers"],
            L.Unit(entry["unit"]["expose"], tuple(entry["unit"]["relationships"])),
            leaves_out=tuple(entry.get("leavesOut", ())),
        )
        for entry in block["entries"]
    ]
    unit = L.Unit(block["unit"]["expose"], tuple(block["unit"]["relationships"]))
    again = L.compose(entries, block["total"]["delta"], unit)
    assert Decimal(block["total"]["epsilon"]) >= again.epsilon
    assert Decimal(block["total"]["epsilon"]) - again.epsilon < Decimal("0.000001")
    assert Decimal(block["total"]["deltaConverted"]) == again.delta_c
    assert written["mechanisms"] == ["gaussian"]
    assert written["budget"]["rho"] == "1"
    assert written["budget"]["delta"] == "0.000000001"


def test_each_ledger_of_a_receipt_is_a_privacy_statement_ledger() -> None:
    from jsonschema import Draft202012Validator

    spec = (
        Path(__file__).resolve().parents[2] / "docs" / "spec" / "privacy-statement-1-0.schema.json"
    )
    schema: Dict[str, Any] = json.loads(spec.read_text(encoding="utf-8"))
    ledger_schema = schema["$defs"]["Predicate"]["properties"]["ledger"]
    validator = Draft202012Validator({**ledger_schema, "$defs": schema["$defs"]})
    ledger = _ledger(
        _entry("a", L.ComposedDpEvent((GAUSS, GAUSS))),
        _entry("b", L.ZCDpEvent(Decimal("0.2"))),
        _entry("c", L.ZCDpEvent(Decimal("3")), covers="partial", leaves_out=("a row count",)),
    )
    written = receipt_document([ledger], built_in_ceiling(None))
    assert written is not None
    for item in written["ledgers"]:
        validator.validate(item["ledger"])


def test_no_ledger_writes_no_receipt() -> None:
    assert receipt_document([], built_in_ceiling(None)) is None


def test_the_digest_names_the_receipt() -> None:
    written = receipt_document([_ledger(_entry("a", GAUSS))], built_in_ceiling(None))
    assert written is not None
    digest = receipt_digest(written)
    assert digest.startswith("sha256:") and len(digest) == 71
    assert receipt_digest(json.loads(json.dumps(written))) == digest
    written["budget"]["rho"] = "2"
    assert receipt_digest(written) != digest


def test_a_ledger_document_states_a_group_size_and_a_stated_loss() -> None:
    finer = L.Unit("member")
    entry = L.Entry(
        "sha256:" + "d" * 64,
        L.ZCDpEvent(Decimal("0.01")),
        "full",
        finer,
        group_size=3,
        stated=L.Stated(Decimal("1"), Decimal("0.000001")),
    )
    total = L.compose([entry], "1e-9", UNIT)
    (written,) = ledger_document([entry], UNIT, total)["entries"]
    assert written["groupSize"] == 3
    assert written["stated"] == {"epsilon": "1", "delta": "0.000001"}


# -- the plan names the receipt, and apply reads it back ---------------------------------------

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "private-telco"


def _bundle(tmp_path: Path) -> Path:
    from flux_engine.cli._init import run_init

    profile: Dict[str, Any] = json.loads((FIXTURE / "telco.profile.json").read_text("utf-8"))
    (tmp_path / "telco.profile.json").write_text(json.dumps(profile), encoding="utf-8")
    result = run_init(
        str(tmp_path / "bundle"),
        contract=str(FIXTURE / "telco.fluid.yaml"),
        profile=str(tmp_path / "telco.profile.json"),
    )
    assert result.exit_code == 0, result.stderr
    return tmp_path / "bundle"


@pytest.mark.integration
def test_a_plan_on_a_private_release_names_its_receipt(tmp_path: Path) -> None:
    from flux_engine.stages.apply import apply
    from flux_engine.stages.plan import plan

    bundle = _bundle(tmp_path)
    state = tmp_path / "state"
    planned = plan(bundle, state_dir=state, profile=tmp_path / "telco.profile.json")
    assert planned.exit_code == 0, planned.stderr
    run_dir = Path(planned.artifacts["run_dir"])
    receipt = json.loads((run_dir / "privacy-receipt.json").read_text("utf-8"))
    document = json.loads((run_dir / "plan.json").read_text("utf-8"))
    assert document["privacyReceipt"] == receipt_digest(receipt)
    (item,) = receipt["ledgers"]
    assert item["ledger"]["entries"][0]["release"] == document["profileDigest"]

    committed = apply(bundle, run_id=planned.artifacts["run_id"], state_dir=state)
    assert committed.exit_code == 0, committed.stderr
    digest = json.loads((run_dir / "run-digest.json").read_text("utf-8"))
    assert digest["privacyReceipt"] == document["privacyReceipt"]


@pytest.mark.integration
def test_a_swapped_receipt_is_refused_before_the_run_is_read(tmp_path: Path) -> None:
    from flux_engine.stages.apply import apply
    from flux_engine.stages.plan import plan

    bundle = _bundle(tmp_path)
    state = tmp_path / "state"
    planned = plan(bundle, state_dir=state, profile=tmp_path / "telco.profile.json")
    run_dir = Path(planned.artifacts["run_dir"])
    path = run_dir / "privacy-receipt.json"
    receipt = json.loads(path.read_text("utf-8"))
    receipt["budget"]["rho"] = "2"
    path.write_text(json.dumps(receipt), encoding="utf-8")
    refused = apply(bundle, run_id=planned.artifacts["run_id"], state_dir=state)
    assert refused.exit_code != 0
    assert refused.error_code == "FLX-2102", refused.stderr
    assert "privacyReceipt" in refused.stderr
    path.unlink()
    again = apply(bundle, run_id=planned.artifacts["run_id"], state_dir=state)
    assert again.error_code == "FLX-2102", again.stderr


@pytest.mark.integration
def test_a_plan_on_no_release_names_no_receipt(tmp_path: Path) -> None:
    from flux_engine.stages.plan import plan
    from tests.stages.conftest import FIXTURE_BUNDLE

    planned = plan(FIXTURE_BUNDLE, state_dir=tmp_path / "state")
    assert planned.exit_code == 0, planned.stderr
    run_dir = Path(planned.artifacts["run_dir"])
    assert "privacyReceipt" not in json.loads((run_dir / "plan.json").read_text("utf-8"))
    assert not (run_dir / "privacy-receipt.json").exists()


@pytest.mark.integration
def test_a_clone_starts_from_a_run_that_has_a_receipt(tmp_path: Path) -> None:
    from flux_engine.clone.run import _genesis
    from flux_engine.stages.apply import apply
    from flux_engine.stages.plan import plan

    bundle = _bundle(tmp_path)
    state = tmp_path / "state"
    planned = plan(bundle, state_dir=state, profile=tmp_path / "telco.profile.json")
    run_id = planned.artifacts["run_id"]
    assert apply(bundle, run_id=run_id, state_dir=state).exit_code == 0
    # The clone's scratch copy of the run carries the receipt, so the recorded plan is read past
    # it (no FLX-2102); this bundle then has no continuation to clone, the next thing checked.
    with pytest.raises(FluxError) as caught:
        _genesis(
            bundle, run_id=run_id, state_dir=state, simulation_id=None, zone=None, tick_ms=1000
        )
    assert caught.value.code.code == "FLX-3403", str(caught.value)


@pytest.mark.integration
def test_a_receipt_beside_a_plan_that_names_none_is_refused(tmp_path: Path) -> None:
    from flux_engine.stages.apply import apply
    from flux_engine.stages.plan import plan
    from tests.stages.conftest import FIXTURE_BUNDLE

    state = tmp_path / "state"
    planned = plan(FIXTURE_BUNDLE, state_dir=state)
    run_dir = Path(planned.artifacts["run_dir"])
    (run_dir / "privacy-receipt.json").write_text('{"receiptFormat": "1-0-0"}', encoding="utf-8")
    refused = apply(FIXTURE_BUNDLE, run_id=planned.artifacts["run_id"], state_dir=state)
    assert refused.error_code == "FLX-2102", refused.stderr
    assert "names no privacyReceipt" in refused.stderr


@pytest.mark.integration
@pytest.mark.parametrize("form", ["a key twice", "a float"])
def test_a_receipt_two_readers_could_read_differently_is_refused(tmp_path: Path, form: str) -> None:
    from flux_engine.stages.apply import apply
    from flux_engine.stages.plan import plan

    bundle = _bundle(tmp_path)
    state = tmp_path / "state"
    planned = plan(bundle, state_dir=state, profile=tmp_path / "telco.profile.json")
    path = Path(planned.artifacts["run_dir"]) / "privacy-receipt.json"
    text = path.read_text("utf-8").strip()
    if form == "a key twice":
        # The last key wins for this reader, so the digest is the plan's; a first-key reader
        # would read another budget.
        path.write_text('{"budget": {"rho": "9"}, ' + text[1:], encoding="utf-8")
    else:
        path.write_text(text[:-1] + ', "x": 1.5}', encoding="utf-8")
    refused = apply(bundle, run_id=planned.artifacts["run_id"], state_dir=state)
    assert refused.error_code == "FLX-2102", refused.stderr


@pytest.mark.integration
def test_a_receipt_ledger_passes_a_privacy_statements_ledger_check(tmp_path: Path) -> None:
    """A statement carries the receipt's ledger unchanged: its release entry is the stated loss's
    event (PRIVACY-STATEMENT-SPEC.md section 3.4), and its total recomputes."""
    from flux_engine.stages.plan import plan
    from flux_stats import privacy_statement as ps

    bundle = _bundle(tmp_path)
    profile: Dict[str, Any] = json.loads((tmp_path / "telco.profile.json").read_text("utf-8"))
    planned = plan(bundle, state_dir=tmp_path / "state", profile=tmp_path / "telco.profile.json")
    receipt = json.loads(
        (Path(planned.artifacts["run_dir"]) / "privacy-receipt.json").read_text("utf-8")
    )
    (item,) = receipt["ledgers"]
    block = item["ledger"]
    release = block["entries"][0]
    assert release["event"] == {
        "class_name": "ZCDpEvent",
        "rho": profile["privacy"]["privacyLoss"]["rho"],
    }
    assert Decimal(item["spent"]["rho"]) <= Decimal(profile["privacy"]["privacyLoss"]["rho"])

    def compose(entries: Any, delta: str, unit: Any) -> Any:
        read = [
            L.Entry(
                entry["release"],
                L.parse_event(entry["event"]),
                entry["covers"],
                L.Unit(entry["unit"]["expose"], tuple(entry["unit"]["relationships"])),
                leaves_out=tuple(entry.get("leavesOut", ())),
                group_size=entry.get("groupSize"),
            )
            for entry in entries
        ]
        total = L.compose(read, delta, L.Unit(unit["expose"], tuple(unit["relationships"])))
        return total.epsilon, total.delta_c

    predicate = {
        "release": {
            "digest": release["release"],
            "privacy": {**profile["privacy"], "covers": "full"},
        },
        "ledger": block,
    }
    found: list = []
    ps._rule_ledger(predicate, found, ps.LedgerHooks(L.parse_event, compose))
    assert found == []


def test_a_set_with_no_full_cover_entry_is_written_with_no_total() -> None:
    partial = _entry("a", L.ZCDpEvent(Decimal("0.2")), covers="partial", leaves_out=("a count",))
    written = receipt_document([_ledger(partial)], built_in_ceiling(None))
    assert written is not None
    (item,) = written["ledgers"]
    assert "ledger" not in item
    assert item["uncovered"]["complete"] is False
    assert "total" not in item["uncovered"]
    assert item["spent"] == {"rho": "0.2", "atLeast": True}
