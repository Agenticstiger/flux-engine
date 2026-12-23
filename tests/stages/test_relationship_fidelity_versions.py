# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A statistic over a relationship whose parent is a history: refused, never counted on some version.

``tests/fixtures/history-asof`` is copied. An invoice names a subscription by its natural key, and a
subscription has several versions, so the key finds several parent rows. A path of a rule reads one of
them, the version valid on the invoice's date, because the Simulation's ``asOf`` entry says which date.
A profile's joined-row table says no such thing: its joined row is a child row with the parent row its
key finds (PROFILE-SPEC section 5). So ``verify`` and ``ship`` refuse the statistic (``FLX-5005``):

* over the relationship itself, with an ``asOf`` entry and without one;
* over another relationship, for a rule that reads through the as-of link.

Each case first shows, by a join the test makes over the written rows, what a count would have hung on.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional

import pytest
import yaml

from flux_stats.profile import SCHEMA_URL_1_8_0
from tests.bundles import repin_contract

from .test_asof_run import AMOUNTS, FIXTURE, NAMESPACE, moment, valid_version
from .test_relationship_fidelity import _rows, _statistic, profile_of_the_columns
from .test_scorecard_stages import Pinned, Unpinned

pytestmark = pytest.mark.integration

OF_PLAN = "amount_of_plan"
POSITIVE = "amount_is_positive"
KEYS = {
    "subscription": ("subscription_version", "subscription_id"),
    "customer": ("customer", "customer_id"),
}


def _bundle(root: Path, *, over: str, rules: List[str], as_of: bool = True) -> Path:
    """The fixture with a customer on each invoice, and *rules* declared over the relationship *over*."""
    target = root / "source"
    shutil.copytree(FIXTURE, target)
    contract, simulation = target / "subscriptions.fluid.yml", target / "simulation.flux.yml"
    declared = yaml.safe_load(contract.read_text("utf-8"))
    (invoice,) = [entry for entry in declared["exposes"] if entry["exposeId"] == "invoice"]
    held = invoice["contract"]
    held["schema"].append({"name": "customer_id", "type": "INT", "required": True})
    held["invariants"].append({"id": POSITIVE, "check": "amount > 0"})
    if not as_of:
        # Only an as-of link reads a column that changes from one version to the next.
        held["invariants"] = [rule for rule in held["invariants"] if rule["id"] != OF_PLAN]
    invoice["semantics"]["relationships"].append(
        {
            "name": "customer",
            "to": "customer",
            "fromColumns": ["customer_id"],
            "toColumns": ["customer_id"],
            "cardinality": "many_to_one",
            "joinType": "inner",
        }
    )
    contract.write_text(yaml.safe_dump(declared, sort_keys=False), "utf-8")
    repin_contract(contract, simulation, "billing.subscriptions")
    document = yaml.safe_load(simulation.read_text("utf-8"))
    namespace = document["extensions"][NAMESPACE]
    if not as_of:
        del namespace["asOf"]
    fidelity = namespace["emits"]["invoice"]["fidelity"]
    fidelity["columns"]["amount"] = {"range": {"min": "19", "max": "99"}}
    tolerance = {"type": "distance", "measure": "totalVariation", "max": "0.05"}
    fidelity["relationships"] = [
        {"relationship": over, "rules": [{"rule": rule, "tolerance": tolerance} for rule in rules]}
    ]
    # The anchor under which the shared helper writes the profile's pin.
    document["extensions"][NAMESPACE] = {"emits": namespace.pop("emits"), **namespace}
    simulation.write_text(yaml.safe_dump(document, sort_keys=False, width=1000), "utf-8")
    return target


class _Checked(NamedTuple):
    run: Pinned
    leg: Dict[str, Any]
    verify_exit: int
    shipped: Any


def _checked(root: Path, bundle: Path, over: str, rules: List[str]) -> _Checked:
    """The run compared with a profile of its own columns in which every joined row holds each rule."""
    invoices = 600
    first = Unpinned(root / "first", source=bundle)
    profile = profile_of_the_columns(first.run_dir)
    parent, key = KEYS[over]
    for table in (parent, "invoice"):
        columns = profile["tables"][table]["columns"]
        columns.setdefault(key, {"domain": "number", "statistics": []})
    profile["_schemaURL"], profile["withoutNoise"] = SCHEMA_URL_1_8_0, ["joinedRows"]
    profile["relationships"] = [
        {
            "name": over,
            "parent": {"table": parent, "columns": [key]},
            "child": {"table": "invoice", "columns": [key]},
            "statistics": [],
            "rules": [
                {"rule": rule, "statistics": [_statistic([0, invoices], [])]} for rule in rules
            ],
        }
    ]
    run = Pinned(root / "pinned", profile, source=bundle)
    result = run.verify(profile=run.profile)
    shipped = run.ship(root / "out", profile=run.profile)
    return _Checked(run, result.artifacts["fidelity"]["invoice"], result.exit_code, shipped)


def _refused(checked: _Checked) -> Dict[str, str]:
    """The code of each refusal of the invoices' leg, by the statistic; ``verify`` and ``ship`` agree."""
    assert checked.verify_exit == 1 and checked.leg["status"] == "failed"
    assert checked.shipped.exit_code == 1 and checked.shipped.error_code == "FLX-8001"
    for refusal in checked.leg["refusals"]:
        assert f"{refusal['code']}: {refusal['reason']}" in checked.shipped.stdout
        assert (
            "'subscription_version' keeps versions of its rows under the key" in refusal["reason"]
        )
    return {refusal["propertyId"]: refusal["code"] for refusal in checked.leg["refusals"]}


def _versions(run_dir: Path) -> Dict[int, List[Dict[str, Any]]]:
    chains: Dict[int, List[Dict[str, Any]]] = {}
    for row in _rows(run_dir, "subscription_version"):
        chains.setdefault(row["subscription_id"], []).append(row)
    return {key: sorted(rows, key=lambda row: row["valid_from"]) for key, rows in chains.items()}


def _holds(invoice: Dict[str, Any], version: Optional[Dict[str, Any]]) -> bool:
    return version is not None and invoice["amount"] == AMOUNTS[version["plan"]]


def _assert_the_version_decides(run_dir: Path) -> None:
    """Every amount follows the version valid on the invoice's date, and many differ from the first's."""
    chains, invoices = _versions(run_dir), _rows(run_dir, "invoice")
    assert len(invoices) == 600
    for invoice in invoices:
        versions = chains[invoice["subscription_id"]]
        assert _holds(invoice, valid_version(versions, moment(invoice["invoice_date"])))
    first = [_holds(invoice, chains[invoice["subscription_id"]][0]) for invoice in invoices]
    assert 0 < sum(first) < 550, "a count over the first version would call right rows wrong"


def test_over_an_as_of_link_the_statistic_is_refused(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path, over="subscription", rules=[OF_PLAN, POSITIVE])
    checked = _checked(tmp_path, bundle, "subscription", [OF_PLAN, POSITIVE])
    _assert_the_version_decides(checked.run.run_dir)
    assert _refused(checked) == {
        f"relationship:subscription:rule:{OF_PLAN}": "FLX-5005",
        f"relationship:subscription:rule:{POSITIVE}": "FLX-5005",
    }
    assert "notes" not in checked.leg, "nothing was counted, so nothing is said of a count"


def test_over_a_history_with_no_as_of_entry_the_statistic_is_refused(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path, over="subscription", rules=[POSITIVE], as_of=False)
    checked = _checked(tmp_path, bundle, "subscription", [POSITIVE])
    chains = _versions(checked.run.run_dir)
    joined = [len(chains[row["subscription_id"]]) for row in _rows(checked.run.run_dir, "invoice")]
    assert len(joined) == 600 < sum(joined), "a join on the key makes more rows than there are"
    assert _refused(checked) == {f"relationship:subscription:rule:{POSITIVE}": "FLX-5005"}


def test_a_rule_that_reads_through_an_as_of_link_is_refused_over_another_relationship(
    tmp_path: Path,
) -> None:
    """The other rule reads no version, so it is counted: the refusal is of one statistic."""
    bundle = _bundle(tmp_path, over="customer", rules=[OF_PLAN, POSITIVE])
    checked = _checked(tmp_path, bundle, "customer", [OF_PLAN, POSITIVE])
    _assert_the_version_decides(checked.run.run_dir)
    assert _refused(checked) == {f"relationship:customer:rule:{OF_PLAN}": "FLX-5005"}
    assert [entry["propertyId"] for entry in checked.leg["outside"]] == [
        f"relationship:customer:rule:{OF_PLAN}"
    ]
