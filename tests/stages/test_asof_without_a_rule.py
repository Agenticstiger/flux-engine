# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""An ``asOf`` entry dates every read through its link, whether or not its table has a rule (ADR 0017 section 8).

A payment names an invoice and an invoice names a subscription, a history. The entry is the invoice's,
which has no rule of its own, so only the payment reads through the link. The payment reads the
version of the subscription valid on the invoice's date, as it does when the invoice has a rule.

Every expected value comes from a join the test makes over the written rows, never from the engine. A
plan recorded before the entry of such a table was read has no ``linkedRows`` key and replays its bytes.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional

import pytest
import yaml

from flux_engine.core.digest import digest_of_document
from flux_engine.core.errors import FluxError
from flux_engine.stages import _parallel as parallel
from flux_engine.stages import pipeline
from flux_engine.stages.apply import load_recorded_plan
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.replay import replay
from flux_engine.stages.verify import verify

from ._fleet import plan_refused, run_bundle
from ._same_run import (
    assert_same_run_at_one_and_four_jobs,
    assert_shares_join_to_the_run,
    plan_naming,
)
from .test_asof_run import NAMESPACE, valid_version
from .test_declared_range_replay import recorded_digest, run_as_before
from .test_history_run import _rows, _subscriptions
from .test_verify_as_of_links import ON_THE_CHAIN, PLAN_THEN, WIDE, Row, _bundle, _column

pytestmark = pytest.mark.integration

KEY = "linkedRows"
STATUS_THEN = {
    "id": "status_then",
    "language": "flux-expr/2",
    "derive": "status_then",
    "expr": "invoice.subscription.status",
}
REGION_THEN = {
    "id": "region_then",
    "language": "flux-expr/2",
    "derive": "region_then",
    "expr": "subscription.customer.region",
}
READS = ("plan_then", "status_then", "booked_on")
Edit = Callable[[Dict[str, Any], Dict[str, Any]], None]


def _nothing(contracts: Dict[str, Any], namespace: Dict[str, Any]) -> None:
    """No change to the bundle."""


def _case(root: Path, *, ruled: bool = False, read: bool = True, edit: Edit = _nothing) -> Path:
    """The as-of bundle whose invoice has no rule, unless *ruled* gives it a check every row meets.

    An invoice in five names no subscription, and the dates run from before the first version. When
    *read*, a payment reads a tracked column, one every version shares and a date within the
    version, all through ``invoice.subscription``. *edit* changes the exposes and the namespace last.
    """
    root.mkdir(parents=True, exist_ok=True)
    bundle = _bundle(root, lambda namespace: None)
    contract, simulation = bundle / "subscriptions.fluid.yml", bundle / "simulation.flux.yml"
    declared = yaml.safe_load(contract.read_text("utf-8"))
    by_id = {entry["exposeId"]: entry for entry in declared["exposes"]}
    invoice, payment = by_id["invoice"], by_id["payment"]
    del invoice["contract"]["invariants"]
    if ruled:
        invoice["contract"]["invariants"] = [{"id": "amount_floor", "check": "amount >= 0"}]
    for column in invoice["contract"]["schema"]:
        column["required"] = column["required"] and column["name"] != "subscription_id"
    invoice["semantics"]["relationships"][0]["joinType"] = "left"
    payment["contract"]["schema"].append(_column("status_then", "STRING"))

    document = yaml.safe_load(simulation.read_text("utf-8"))
    namespace = document["extensions"][NAMESPACE]
    columns = namespace["emits"]["invoice"]["fidelity"]["columns"]
    columns["amount"] = {"range": {"min": "10", "max": "99"}}
    columns["invoice_date"] = WIDE
    columns["subscription_id"] = {"nullFraction": "0.2"}
    payments = namespace["emits"]["payment"]
    payments["fidelity"]["columns"]["status_then"] = {
        "levels": {"active": "0.8", "cancelled": "0.2"}
    }
    if read:
        payments["rules"] = [PLAN_THEN, STATUS_THEN]
        namespace["within"] = [ON_THE_CHAIN]
    edit(by_id, namespace)
    digest = digest_of_document(declared, subject="contractDigest:billing.subscriptions").value
    for emit in document["spec"]["emits"]:
        emit["provenance"]["contractDigest"] = digest
    contract.write_text(yaml.safe_dump(declared, sort_keys=False), "utf-8")
    simulation.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return bundle


class _Paid(NamedTuple):
    """A payment, its invoice, and the versions of the invoice's subscription: valid on its date, and first."""

    payment: Row
    invoice: Row
    valid: Optional[Row]
    first: Optional[Row]


def _paid(layout: RunLayout) -> List[_Paid]:
    chains = _subscriptions(_rows(layout, "subscription_version"))
    invoices = {row["invoice_id"]: row for row in _rows(layout, "invoice")}
    found = []
    for payment in _rows(layout, "payment"):
        invoice = invoices[payment["invoice_id"]]
        versions = chains.get(invoice["subscription_id"], [])
        valid = valid_version(versions, date.fromisoformat(invoice["invoice_date"]))
        found.append(_Paid(payment, invoice, valid, versions[0] if versions else None))
    return found


def _inside(day: str, version: Row) -> bool:
    return bool(version["from_on"] <= day and (version["to_on"] is None or day <= version["to_on"]))


class _Run(NamedTuple):
    bundle: Path
    state: Path
    layout: RunLayout


def _made(root: Path, *, ruled: bool) -> _Run:
    bundle = _case(root, ruled=ruled)
    return _Run(bundle, root / "state", run_bundle(bundle, root / "state"))


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> _Run:
    """One run of the bundle whose invoice has no rule."""
    return _made(tmp_path_factory.mktemp("bare"), ruled=False)


@pytest.fixture(scope="module", params=[False, True], ids=["no-rule", "a-rule"])
def either(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory, made: _Run
) -> _Run:
    """The run of the bundle whose invoice has no rule, and of the one whose invoice has a check."""
    return _made(tmp_path_factory.mktemp("ruled"), ruled=True) if request.param else made


# --- the read -----------------------------------------------------------------------------------


def test_the_run_holds_a_null_key_an_uncovered_date_and_a_later_version(either: _Run) -> None:
    paid = _paid(either.layout)
    unlinked = [row for row in paid if row.invoice["subscription_id"] is None]
    uncovered = [row for row in paid if row.first is not None and row.valid is None]
    later = [row for row in paid if row.valid is not None and row.valid != row.first]
    assert unlinked and uncovered and later


def test_a_rule_reads_the_version_valid_on_the_date_of_a_table(either: _Run) -> None:
    for row in _paid(either.layout):
        version = row.valid or {"plan": None, "status": None}
        assert row.payment["plan_then"] == version["plan"]
        assert row.payment["status_then"] == version["status"]


def test_a_date_lies_within_the_version_valid_on_the_date_of_a_table(
    either: _Run,
) -> None:
    covered = [row for row in _paid(either.layout) if row.valid is not None]
    assert covered
    outside = [row for row in covered if not _inside(row.payment["booked_on"], row.valid or {})]
    assert outside == []


def test_verify_passes_the_run(either: _Run) -> None:
    verified = verify(either.bundle, run_id=either.layout.run_id, state_dir=either.state)
    assert verified.success, verified.stderr
    lines = {line["rule"]: line for line in verified.artifacts["rules"]["emits"]["payment"]}
    for rule in ("plan_then", "status_then", "within:invoice.subscription.booked_on"):
        assert lines[rule]["total"] > 0 and lines[rule]["satisfied"] == lines[rule]["total"], rule


def test_an_entry_on_the_first_of_two_links_dates_the_read(tmp_path: Path) -> None:
    """The invoice reads its own link: ``subscription.customer.region``, the entry on ``subscription``."""

    def edit(contracts: Dict[str, Any], namespace: Dict[str, Any]) -> None:
        contracts["invoice"]["contract"]["schema"].append(_column("region_then", "STRING"))
        invoices = namespace["emits"]["invoice"]
        invoices["fidelity"]["columns"]["region_then"] = {"levels": {"eu": "0.6", "us": "0.4"}}
        invoices["rules"] = [REGION_THEN]

    layout = run_bundle(_case(tmp_path, read=False, edit=edit), tmp_path / "state")
    regions = {row["customer_id"]: row["region"] for row in _rows(layout, "customer")}
    paid = _paid(layout)
    assert any(row.valid is None and row.first is not None for row in paid)
    for row in paid:
        expected = None if row.valid is None else regions[row.valid["customer_id"]]
        assert row.invoice["region_then"] == expected


@pytest.mark.parametrize("ruled", [False, True], ids=["no-rule", "a-rule"])
def test_a_required_column_is_refused_where_a_date_finds_no_version(
    tmp_path: Path, ruled: bool
) -> None:
    def edit(contracts: Dict[str, Any], namespace: Dict[str, Any]) -> None:
        for column in contracts["payment"]["contract"]["schema"]:
            column["required"] = column["required"] or column["name"] == "status_then"

    refused = plan_refused(_case(tmp_path, ruled=ruled, edit=edit), tmp_path / "state")
    assert "FLX-3202" in refused.stderr and "status_then" in refused.stderr


# --- one run, however it is cut -----------------------------------------------------------------


def test_the_run_is_the_same_at_one_and_four_jobs_and_in_shares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _case(tmp_path)
    monkeypatch.setattr(parallel, "MIN_ROWS_PER_JOB", 100)
    assert_same_run_at_one_and_four_jobs(bundle)
    assert_shares_join_to_the_run(bundle, tmp_path, run_bundle, 3, ["invoice", "payment"])


# --- the plan key and the runs without it ---------------------------------------------------------


def test_the_plan_of_a_table_with_a_rule_has_no_key(tmp_path: Path) -> None:
    layout = run_bundle(_case(tmp_path, ruled=True), tmp_path / "state")
    assert KEY not in load_recorded_plan(layout)


def test_the_plan_names_the_entries_and_the_run_replays(made: _Run) -> None:
    assert load_recorded_plan(made.layout)[KEY] == "named"
    recorded = made.layout.emit_path("payment").read_bytes()
    digest = recorded_digest(made.state, made.layout.run_id)
    replayed = replay(
        made.bundle, run_id=made.layout.run_id, assert_digest=digest, state_dir=made.state, jobs=4
    )
    assert replayed.success, replayed.stderr
    assert made.layout.emit_path("payment").read_bytes() == recorded


def test_a_plan_recorded_without_the_key_replays_its_own_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def edit(contracts: Dict[str, Any], namespace: Dict[str, Any]) -> None:
        # A plan without the key could not read a tracked column over the link.
        namespace["emits"]["payment"]["rules"] = [STATUS_THEN]

    bundle, state = _case(tmp_path, edit=edit), tmp_path / "state"
    layout, digest = run_as_before(
        bundle,
        state,
        monkeypatch,
        "_planned_with_projections",
        era=pipeline.PlanEra(linked_rows=False),
    )
    assert KEY not in load_recorded_plan(layout)
    recorded = layout.emit_path("payment").read_bytes()
    paid = _paid(layout)
    assert any(row.valid is None and row.payment["status_then"] is not None for row in paid)
    for jobs in (1, 4):
        replayed = replay(
            bundle, run_id=layout.run_id, assert_digest=digest, state_dir=state, jobs=jobs
        )
        assert replayed.success, replayed.stderr
        assert layout.emit_path("payment").read_bytes() == recorded
    planned = run_bundle(bundle, tmp_path / "new")
    assert load_recorded_plan(planned)[KEY] == "named"
    assert planned.emit_path("payment").read_bytes() != recorded


def test_an_entry_nothing_reads_leaves_the_plan_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _case(tmp_path, read=False)
    before, _ = run_as_before(
        bundle,
        tmp_path / "before",
        monkeypatch,
        "_planned_with_projections",
        era=pipeline.PlanEra(linked_rows=False),
    )
    after = run_bundle(bundle, tmp_path / "after")
    assert KEY not in load_recorded_plan(after)
    assert load_recorded_plan(after)["planDigest"] == load_recorded_plan(before)["planDigest"]


def test_a_plan_with_a_value_this_engine_does_not_know_is_refused(
    made: _Run, tmp_path: Path
) -> None:
    moved = plan_naming(tmp_path / "state", made.layout, KEY, "someTables")
    with pytest.raises(FluxError, match=f"FLX-2102.*{KEY}"):
        load_recorded_plan(moved)
