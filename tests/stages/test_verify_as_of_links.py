# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``verify`` follows an as-of link as the run did, wherever it lies (ADR 0017 section 8, ADR 0024 section 8).

An invoice names a subscription, a history, and reads it as of its own date; a payment names an
invoice, so a path from the payment crosses the as-of link of another emit. The subscription's
lifetime is a copy of its version's window, so it differs from one version to the next.

Every expected count comes from a join the test makes over the written rows, never from the engine.
A run whose dates lie inside the first version and outside the one valid on the invoice's date has to
fail, a right run has to pass, and a line with nothing to compare is not scored.
"""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

import pytest
import yaml

from flux_engine.concordance.rule_shares import RuleSource, rule_shares, stored_rows
from flux_engine.generator.rules import model_from_contract
from flux_engine.seam.asof import AsOfEntry
from flux_engine.seam.history import history_entries_of
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.run import run
from flux_engine.stages.ship import ship
from flux_engine.stages.verify import verify
from flux_stats.profile import SCHEMA_URL_1_3_0
from tests.bundles import repin_contract
from tests.stats.profiles import profile_from_rows

from .test_asof_run import FIXTURE, NAMESPACE, flux, run_cli, valid_version, verify_cli
from .test_history_run import _rows, _subscriptions
from .test_scorecard_stages import Unpinned, _pinned_bundle
from .test_verify_linked_group import _compiled
from .test_verify_linked_group import _rows as _emitted

pytestmark = pytest.mark.integration

ROWS = 600
WIDE = {"range": {"min": "2023-01-01", "max": "2026-12-31"}}
IN_2026 = {"range": {"min": "2026-01-01", "max": "2026-12-31"}}
ON_THE_LINK = {"emit": "invoice", "relationship": "subscription", "date": "paid_on"}
ON_THE_CHAIN = {"emit": "payment", "relationship": "invoice.subscription", "date": "booked_on"}
PLAN_THEN = {
    "id": "plan_then",
    "language": "flux-expr/2",
    "derive": "plan_then",
    "expr": "invoice.subscription.plan",
}

#: Every emit of the bundle, each with a fidelity block, so ``ship`` wants a slice of each.
EMITS = (
    "customer",
    "invoice",
    "payment",
    "subscription_change",
    "subscription_current",
    "subscription_month",
    "subscription_version",
)

Row = Dict[str, Any]
Edit = Callable[[Dict[str, Any]], None]


def _column(name: str, kind: str, required: bool = False) -> Row:
    return {"name": name, "type": kind, "required": required}


def _contract(document: Row) -> None:
    """The subscription's lifetime copied from its version's window, a date on the invoice, and payments."""
    by_id = {entry["exposeId"]: entry for entry in document["exposes"]}
    version, invoice = by_id["subscription_version"]["contract"], by_id["invoice"]["contract"]
    version["schema"] += [_column("from_on", "DATE"), _column("to_on", "DATE")]
    version["invariants"] = [
        {"id": "from_copy", "derive": "from_on", "expr": "valid_from"},
        {"id": "to_copy", "derive": "to_on", "expr": "valid_to"},
    ]
    for column in invoice["schema"]:
        column["required"] = column["required"] and column["name"] != "amount"
    invoice["schema"].append(_column("paid_on", "DATE"))
    link = {
        "name": "invoice",
        "to": "invoice",
        "fromColumns": ["invoice_id"],
        "toColumns": ["invoice_id"],
        "cardinality": "many_to_one",
        "joinType": "inner",
    }
    place = {"database": "billing", "table": "payment", "region": "eu-west-1"}
    document["exposes"].append(
        {
            "exposeId": "payment",
            "kind": "table",
            "binding": {"platform": "aws", "format": "glue_table", "location": place},
            "contract": {
                "schema": [
                    _column("payment_id", "INT", True),
                    _column("invoice_id", "INT", True),
                    _column("booked_on", "DATE"),
                    _column("plan_then", "STRING"),
                ]
            },
            "semantics": {
                "entities": [{"name": "payment", "type": "primary", "expr": "payment_id"}],
                "relationships": [link],
            },
        }
    )


def _bundle(tmp_path: Path, edit: Edit) -> Path:
    """The as-of fixture with the lifetime, the date and the payments, its namespace changed by *edit*."""
    target = tmp_path / "bundle"
    shutil.copytree(FIXTURE, target)
    contract, simulation = target / "subscriptions.fluid.yml", target / "simulation.flux.yml"
    declared = yaml.safe_load(contract.read_text("utf-8"))
    _contract(declared)
    contract.write_text(yaml.safe_dump(declared, sort_keys=False), "utf-8")
    repin_contract(contract, simulation, "billing.subscriptions")
    document = yaml.safe_load(simulation.read_text("utf-8"))
    document["spec"]["emits"].append({**document["spec"]["emits"][0], "exposeId": "payment"})
    namespace = document["extensions"][NAMESPACE]
    emits = namespace["emits"]
    emits["payment"] = json.loads(json.dumps(emits["invoice"]))
    emits["payment"]["fidelity"]["columns"] = {
        "payment_id": {"range": {"min": "1", "max": str(ROWS)}},
        "booked_on": WIDE,
        "plan_then": {"levels": {"basic": "0.5", "pro": "0.3", "team": "0.2"}},
    }
    emits["payment"]["fidelity"]["properties"][0]["column"] = "payment_id"
    emits["subscription_version"]["fidelity"]["columns"].update(from_on=WIDE, to_on=WIDE)
    emits["invoice"]["fidelity"]["columns"].update(paid_on=WIDE, invoice_date=IN_2026)
    namespace["lifetimes"] = [{"emit": "subscription_version", "start": "from_on", "end": "to_on"}]
    edit(namespace)
    simulation.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return target


def _outside(namespace: Dict[str, Any], *, target: Optional[str]) -> None:
    """Every first version covers early 2023, where every ``paid_on`` lies, and 2026 reads a later one."""
    (history,) = namespace["history"]
    history["versions"] = {"bins": ["2", "3"], "binWeights": ["1"]}
    history["start"] = {"bins": ["2023-01-01", "2023-01-05"], "binWeights": ["1"]}
    history["length"] = {"bins": ["800", "900"], "binWeights": ["1"], "closed": "lower"}
    emits = namespace["emits"]
    emits["invoice"]["fidelity"]["columns"]["paid_on"] = {
        "range": {"min": "2023-02-01", "max": "2023-03-31"}
    }
    namespace["within"] = [ON_THE_LINK if target is None else {**ON_THE_LINK, "target": target}]
    if target is None:
        # The plan refuses a range that could miss the lifetime, by the start's declared range, which
        # only the first versions keep to here.
        emits["subscription_version"]["fidelity"]["columns"].update(
            from_on={"range": {"min": "2023-01-01", "max": "2023-01-05"}},
            to_on={"range": {"min": "2025-01-01", "max": "2026-12-31"}},
        )


class _Read(NamedTuple):
    """One row's date, the version its as-of link reaches by the test's join, and the entity's first."""

    value: Optional[str]
    valid: Optional[Row]
    first: Row

    def inside(self, version: Optional[Row]) -> bool:
        if version is None or self.value is None:
            return False
        own, end = date.fromisoformat(self.value), version["to_on"]
        return date.fromisoformat(version["from_on"]) <= own and (
            end is None or own <= date.fromisoformat(end)
        )


def _reads(layout: RunLayout, emit: str, column: str) -> List[_Read]:
    chains = _subscriptions(_rows(layout, "subscription_version"))
    invoices = {row["invoice_id"]: row for row in _rows(layout, "invoice")}
    found = []
    for row in _rows(layout, emit):
        invoice = invoices[row["invoice_id"]]
        versions = chains[invoice["subscription_id"]]
        on = date.fromisoformat(invoice["invoice_date"])
        found.append(_Read(row[column], valid_version(versions, on), versions[0]))
    return found


def _verified(
    tmp_path: Path, bundle: Path, emit: str, rule: str
) -> Tuple[RunLayout, int, Tuple[int, int, bool]]:
    """The run, the exit code of ``verify``, and what it counts for *rule*: satisfied, total and met."""
    layout = run_cli(bundle, tmp_path / "state")
    done = verify_cli(bundle, tmp_path / "state", layout)
    listed = json.loads(done.stdout)["artifacts"]["rules"]["emits"][emit]
    (found,) = [item for item in listed if item["rule"] == rule]
    return layout, done.returncode, (found["satisfied"], found["total"], found["met"])


# --- runs that do not hold --------------------------------------------------------------------


@pytest.mark.parametrize("target", ["5", None], ids=["a-target", "enforced"])
def test_a_run_whose_dates_lie_in_the_first_version_and_not_in_the_valid_one_fails(
    tmp_path: Path, target: Optional[str]
) -> None:
    bundle = _bundle(tmp_path, lambda namespace: _outside(namespace, target=target))
    layout, code, counted = _verified(tmp_path, bundle, "invoice", "within:subscription.paid_on")
    reads = _reads(layout, "invoice", "paid_on")
    assert len(reads) == ROWS and all(read.valid is not None for read in reads)
    assert all(read.inside(read.first) for read in reads), "the first version would pass them all"
    assert not any(read.inside(read.valid) for read in reads)
    assert counted == (0, ROWS, False)
    assert code == 1
    if target is None:
        return  # ship refuses this run for the start that leaves its declared range, whatever the date
    slices: List[str] = []
    for emit in EMITS:
        path = tmp_path / f"{emit}.ndjson"
        path.write_text("".join(json.dumps(row) + "\n" for row in _rows(layout, emit)), "utf-8")
        slices += ["--committed-slice", f"{emit}=file://{path}"]
    out = tmp_path / "out"
    state = ["--state-dir", str(tmp_path / "state"), "--run-id", layout.run_id]
    shipped = flux("ship", str(bundle), *state, *slices, "-o", str(out), cwd=bundle)
    assert shipped.returncode == 1 and "within:subscription.paid_on" in shipped.stderr
    assert not list(out.glob("*.tgz"))


def test_a_check_no_row_can_hold_for_fails_where_the_link_reaches_no_version(
    tmp_path: Path,
) -> None:
    """Every date the payment draws lies inside the check's bounds, wherever the subscription starts."""
    latest = "ADD_DAYS(invoice.subscription.valid_from, 5000)"
    rule = {
        "id": "booked_in_time",
        "language": "flux-expr/3",
        "check": f"booked_on >= DATE '2000-01-01' AND booked_on <= {latest}",
        "generates": "booked_on",
    }

    def edit(namespace: Dict[str, Any]) -> None:
        namespace["emits"]["payment"]["rules"] = [rule]
        namespace["emits"]["invoice"]["fidelity"]["columns"]["invoice_date"] = WIDE
        namespace["history"][0]["versions"] = {"bins": ["1", "2"], "binWeights": ["1"]}

    layout, code, counted = _verified(
        tmp_path, _bundle(tmp_path, edit), "payment", "booked_in_time"
    )
    without = sum(read.valid is None for read in _reads(layout, "payment", "booked_on"))
    counts = json.loads(layout.receipt_path.read_text("utf-8"))["emits"]["payment"]["rules"]
    assert 0 < without < ROWS and counts["booked_in_time"]["infeasible"] == without
    assert counted == (ROWS - without, ROWS, False)
    assert code == 1


def test_a_line_that_covers_no_row_is_not_scored(tmp_path: Path) -> None:
    """Every invoice is dated before any subscription starts: nothing is compared, so nothing is met."""

    def edit(namespace: Dict[str, Any]) -> None:
        (history,) = namespace["history"]
        history["start"] = {"bins": ["2024-01-01", "2025-07-01"], "binWeights": ["1"]}
        namespace["emits"]["invoice"]["fidelity"]["columns"]["invoice_date"] = {
            "range": {"min": "2023-01-01", "max": "2023-12-31"}
        }
        namespace["within"] = [ON_THE_LINK]

    bundle = _bundle(tmp_path, edit)
    layout = run_cli(bundle, tmp_path / "state")
    assert all(read.valid is None for read in _reads(layout, "invoice", "paid_on"))
    done = verify_cli(bundle, tmp_path / "state", layout)
    found = json.loads(done.stdout)["artifacts"]["rules"]
    line = "within:subscription.paid_on"
    assert line not in {item["rule"] for item in found["emits"].get("invoice", [])}
    (listed,) = [item for item in found["notScored"] if item["fact"] == f"invoice.{line}"]
    assert "it covers no row: its path crosses an as-of link" in listed["reason"]
    assert done.returncode == 0


# --- a property grouped by a column of the version ---------------------------------------------


GROUPS = {"plan": ["basic", "pro", "team"], "status": ["active", "cancelled"]}


def _banded(root: Path, *, by: str = "plan", dated: bool = True, ruled: bool = True) -> Path:
    """The fixture with a band on the invoice and the band's histogram by the subscription's column *by*.

    When *ruled*, the band follows the plan valid on the invoice's date. Else it is drawn by itself, and
    every invoice is dated in 2023, before any subscription starts. *dated* keeps the asOf entry.
    """
    bundle = root / "source"
    shutil.copytree(FIXTURE, bundle)
    contract, simulation = bundle / "subscriptions.fluid.yml", bundle / "simulation.flux.yml"
    declared = yaml.safe_load(contract.read_text("utf-8"))
    (invoice,) = [e["contract"] for e in declared["exposes"] if e["exposeId"] == "invoice"]
    invoice["schema"].append(_column("band", "STRING", True))
    band = "CASE WHEN subscription.plan = 'team' THEN 'high' ELSE 'low' END"
    invoice["invariants"].append({"id": "band_of_plan", "derive": "band", "expr": band})
    if not ruled:
        del invoice["invariants"]
    contract.write_text(yaml.safe_dump(declared, sort_keys=False), "utf-8")
    repin_contract(contract, simulation, "billing.subscriptions")
    document = yaml.safe_load(simulation.read_text("utf-8"))
    namespace = document["extensions"][NAMESPACE]
    if not dated:
        del namespace["asOf"]
    fidelity = namespace["emits"]["invoice"]["fidelity"]
    if not ruled:
        namespace["history"][0]["start"] = {
            "bins": ["2024-01-01", "2025-07-01"],
            "binWeights": ["1"],
        }
        fidelity["columns"]["invoice_date"] = {"range": {"min": "2023-01-01", "max": "2023-12-31"}}
    fidelity["columns"].update(
        {
            "amount": {"range": {"min": "10", "max": "99"}},
            "band": {
                "levels": {"high": "0.3", "low": "0.7"},
                "support": {"values": ["high", "low"]},
                "maxCardinality": 2,
            },
            f"subscription.{by}": {
                "support": {"values": GROUPS[by]},
                "maxCardinality": len(GROUPS[by]),
            },
        }
    )
    fidelity["properties"] = [
        {
            "property": "levelHistogram",
            "column": "band",
            "groupBy": f"subscription.{by}",
            "tolerance": {"type": "distance", "measure": "totalVariation", "max": "0.05"},
        }
    ]
    # The pin goes before `emits`, which `_pinned_bundle` looks for at the head of the namespace.
    document["extensions"][NAMESPACE] = {"emits": namespace.pop("emits"), **namespace}
    simulation.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return bundle


def _first(versions: List[Row], on: date) -> Row:
    return versions[0]


def _bands(
    run_dir: Path, pick: Callable[[List[Row], date], Row], by: str = "plan"
) -> Dict[str, Dict[str, int]]:
    """The invoices' bands by the column *by* of the version *pick* takes of each one's subscription."""
    chains = _subscriptions(_emitted(run_dir, "subscription_version"))
    counts: Dict[str, Dict[str, int]] = {}
    for row in _emitted(run_dir, "invoice"):
        version = pick(chains[row["subscription_id"]], date.fromisoformat(row["invoice_date"]))
        counts.setdefault(version[by], {"high": 0, "low": 0})[row["band"]] += 1
    return counts


def _profiled(
    root: Path, source: Path, run_dir: Path, bands: Dict[str, Dict[str, int]], by: str = "plan"
) -> Any:
    """*source* pinned to a profile of its run's other tables and of *bands*, and that run made again."""
    document: Dict[str, Any] = {}
    for emit in EMITS:
        if emit in ("invoice", "payment"):
            continue
        found = profile_from_rows(_emitted(run_dir, emit), _compiled(run_dir, emit)[0])
        if document:
            document["tables"].update(found["tables"])
        else:
            document = found
    document["_schemaURL"] = SCHEMA_URL_1_3_0
    versions = document["tables"]["subscription_version"]["columns"]
    versions.setdefault("subscription_id", {"domain": "number"})
    versions.setdefault(by, {"domain": "category"})
    rows = sum(sum(found.values()) for found in bands.values())
    statistic = {
        "definition": "levelHistogram/1",
        "levels": ["high", "low"],
        "sampleSize": {"min": rows, "max": rows},
        "disclosure": "none",
        "groupByLink": {
            "parent": {"table": "subscription_version", "columns": ["subscription_id"]},
            "columns": ["subscription_id"],
            "column": by,
        },
        "groups": [
            {
                "group": group,
                "k": sum(found.values()),
                "levelCounts": [found["high"], found["low"]],
                "status": "F",
            }
            for group, found in sorted(bands.items())
        ],
    }
    document["tables"]["invoice"] = {
        "rowCount": rows,
        "columns": {
            "subscription_id": {"domain": "number"},
            "band": {"domain": "category", "statistics": [statistic]},
        },
    }
    bundle, path, _ = _pinned_bundle(root, document, source=source)
    made = run(bundle, state_dir=root / "state", profile=path)
    assert made.success, made.stderr
    at = {"run_id": made.artifacts["plan"]["run_id"], "state_dir": root / "state", "profile": path}
    kept = root / "state" / "runs" / at["run_id"]
    assert _emitted(kept, "invoice") == _emitted(run_dir, "invoice")
    return verify(bundle, **at), ship(bundle, out_dir=root / "out", **at)


def test_a_property_grouped_by_a_tracked_column_groups_by_the_version_valid_on_the_date(
    tmp_path: Path,
) -> None:
    source = _banded(tmp_path)
    run_dir = Unpinned(tmp_path / "first", source).run_dir

    def on_its_date(versions: List[Row], on: date) -> Row:
        found = valid_version(versions, on)
        assert found is not None
        return found

    truth = _bands(run_dir, on_its_date)
    wrong = _bands(run_dir, _first)
    assert {plan: found["low"] == 0 for plan, found in truth.items()} == {
        "basic": False,
        "pro": False,
        "team": True,
    }
    assert min(wrong["team"].values()) > 0, "the first version mixes the bands of a plan"

    # A profile that contradicts the run: its groups are those of the first versions.
    verified, shipped = _profiled(tmp_path / "wrong", source, run_dir, wrong)
    assert verified.artifacts["fidelity"]["invoice"]["status"] == "failed"
    assert not verified.success and not shipped.success
    assert "band@subscription.plan" in shipped.stderr
    assert not list((tmp_path / "wrong" / "out").glob("*.tgz"))

    verified, shipped = _profiled(tmp_path / "truth", source, run_dir, truth)
    assert verified.success, verified.stderr
    assert shipped.success, shipped.stderr


def test_a_tracked_column_behind_a_link_with_no_as_of_entry_is_no_grouping(tmp_path: Path) -> None:
    """Nothing says which version a row reads, so the emit is refused rather than read at the first."""
    source = _banded(tmp_path, dated=False, ruled=False)
    run_dir = Unpinned(tmp_path / "first", source).run_dir
    bands = _bands(run_dir, _first)
    verified, shipped = _profiled(tmp_path / "pinned", source, run_dir, bands)
    leg = verified.artifacts["fidelity"]["invoice"]
    assert [refusal["code"] for refusal in leg["refusals"]] == ["FLX-8001"]
    assert "declare an asOf entry" in leg["refusals"][0]["reason"]
    assert not verified.success and not shipped.success


def test_a_column_every_version_shares_groups_a_row_whatever_its_date(tmp_path: Path) -> None:
    """No invoice's date finds a version, and the status is the subscription's on every one of them."""
    source = _banded(tmp_path, by="status", ruled=False)
    run_dir = Unpinned(tmp_path / "first", source).run_dir
    chains = _subscriptions(_emitted(run_dir, "subscription_version"))
    assert any(len(versions) > 1 for versions in chains.values())
    assert all(len({row["status"] for row in versions}) == 1 for versions in chains.values())
    for row in _emitted(run_dir, "invoice"):
        on = date.fromisoformat(row["invoice_date"])
        assert valid_version(chains[row["subscription_id"]], on) is None
    bands = _bands(run_dir, _first, "status")
    assert set(bands) == set(GROUPS["status"])
    verified, shipped = _profiled(tmp_path / "pinned", source, run_dir, bands, "status")
    assert verified.success, verified.stderr
    assert shipped.success, shipped.stderr


# --- a copy over an as-of link ----------------------------------------------------------------


@pytest.mark.parametrize("sentinel", [False, True], ids=["null", "sentinel"])
@pytest.mark.parametrize("path", ["subscription", "invoice.subscription"], ids=["one", "two"])
def test_a_copy_holds_null_or_its_sentinel_where_its_link_reaches_no_version(
    path: str, sentinel: bool
) -> None:
    """Three rows: one reads the first version, one the second, and one is dated before both."""
    contract = yaml.safe_load((FIXTURE / "subscriptions.fluid.yml").read_text("utf-8"))
    _contract(contract)
    by_id = {entry["exposeId"]: entry["contract"] for entry in contract["exposes"]}
    by_id["invoice"]["schema"].append(_column("plan_then", "STRING"))
    simulation = yaml.safe_load((FIXTURE / "simulation.flux.yml").read_text("utf-8"))
    (history,) = simulation["extensions"][NAMESPACE]["history"]
    del history["emit"]
    emit = "payment" if "." in path else "invoice"
    model = model_from_contract(contract, open_to=frozenset({"subscription_version"}))
    versions = [
        [1, 7, "2024-01-01", "2024-06-01", "basic"],
        [2, 7, "2024-06-01", None, "pro"],
    ]
    dates = ["2024-02-01", "2025-02-01", "2023-02-01"]

    def counted(
        held: List[Optional[str]], entries: Tuple[AsOfEntry, ...], rule: str = "copy"
    ) -> Tuple[int, int, Any]:
        invoices = [[key, 7, on, held[key - 1]] for key, on in enumerate(dates, 1)]
        names = ["subscription_sk", "subscription_id", "valid_from", "valid_to", "plan"]
        tables = {
            "subscription_version": stored_rows(model, "subscription_version", names, versions),
            "invoice": stored_rows(
                model,
                "invoice",
                ["invoice_id", "subscription_id", "invoice_date", "plan_then"],
                invoices,
            ),
            "payment": stored_rows(
                model,
                "payment",
                ["payment_id", "invoice_id", "plan_then"],
                [[key, key, held[key - 1]] for key in (1, 2, 3)],
            ),
        }
        link = {"relationship": path.split(".")[0], "sentinels": {"plan_then": "none"}}
        source = RuleSource(
            extension={"links": [link]} if sentinel else None,
            copies=(("copy", "plan_then", f"{path}.plan", "flux-expr/2"),),
            asof=entries,
            histories=history_entries_of({"history": history}, "subscription_version"),
        )
        shares = rule_shares(contract, emit, tables, source)
        (found,) = [share for share in shares if share.rule_id == rule]
        return found.holds.satisfied, found.holds.total, found.met

    entries = (AsOfEntry("invoice", "subscription", "invoice_date"),)
    if sentinel:
        line = f"sentinel:{path.split('.')[0]}.plan_then"
        assert counted(["basic", "pro", "none"], entries) == (2, 2, True)
        assert counted(["basic", "pro", "none"], entries, line) == (1, 1, True)
        # NULL, and the plan the first version holds, are both no sentinel.
        assert counted(["basic", "pro", None], entries, line) == (0, 1, False)
        assert counted(["basic", "pro", "basic"], entries, line) == (0, 1, False)
        # A row that reaches a version is the copy's, a sentinel there included.
        assert counted(["none", "pro", "none"], entries) == (1, 2, False)
        assert counted(["none", "pro", "none"], entries, line) == (1, 1, True)
        return
    assert counted(["basic", "pro", None], entries) == (3, 3, True)
    assert counted(["basic", "pro", "team"], entries) == (2, 3, False)


# --- a conditional link that is read as of a date -----------------------------------------------


def _links_held(when: str, keys: List[Optional[int]]) -> Tuple[int, int, Any]:
    """What the line of a link conditioned on *when* counts for invoices that hold *keys*, in order.

    The subscription starts in 2024 and the third invoice is dated in 2023, so no version is valid on it.
    """
    contract = yaml.safe_load((FIXTURE / "subscriptions.fluid.yml").read_text("utf-8"))
    simulation = yaml.safe_load((FIXTURE / "simulation.flux.yml").read_text("utf-8"))
    (history,) = simulation["extensions"][NAMESPACE]["history"]
    del history["emit"]
    model = model_from_contract(contract, open_to=frozenset({"subscription_version"}))
    dates = ["2024-02-01", "2025-02-01", "2023-02-01", "2025-02-01"]
    names = ["subscription_sk", "subscription_id", "valid_from", "valid_to", "plan"]
    versions = [
        [1, 7, "2024-01-01", "2024-06-01", "basic"],
        [2, 7, "2024-06-01", None, "pro"],
    ]
    invoices = [
        [number, key, on] for number, (key, on) in enumerate(zip(keys, dates, strict=True), 1)
    ]
    tables = {
        "subscription_version": stored_rows(model, "subscription_version", names, versions),
        "invoice": stored_rows(
            model, "invoice", ["invoice_id", "subscription_id", "invoice_date"], invoices
        ),
    }
    source = RuleSource(
        extension={"links": [{"relationship": "subscription", "when": when}]},
        asof=(AsOfEntry("invoice", "subscription", "invoice_date"),),
        histories=history_entries_of({"history": history}, "subscription_version"),
    )
    shares = rule_shares(contract, "invoice", tables, source)
    (found,) = [share for share in shares if share.rule_id == "link:subscription"]
    return found.holds.satisfied, found.holds.total, found.met


@pytest.mark.parametrize(
    ("when", "keys", "counted"),
    [
        pytest.param(
            "invoice_id <> 3", [7, 7, 7, 7], (3, 4, False), id="a-key-left-with-no-version"
        ),
        pytest.param(
            "invoice_id <> 2", [7, 7, 7, 7], (3, 4, False), id="a-key-left-with-a-version"
        ),
        pytest.param("invoice_id <> 3", [7, 7, None, 7], (3, 3, True), id="the-key-cleared"),
        pytest.param("invoice_id < 4", [7, 7, 7, None], (3, 3, True), id="a-right-key-no-version"),
        pytest.param("invoice_id < 4", [7, 7, 9, None], (2, 2, True), id="a-key-no-row-holds"),
    ],
)
def test_a_conditional_link_covers_each_row_that_holds_its_key(
    when: str, keys: List[Optional[int]], counted: Tuple[int, int, bool]
) -> None:
    """The date decides the version a rule reads, and never whether the row holds the link."""
    assert _links_held(when, keys) == counted


# --- runs that hold ---------------------------------------------------------------------------


def test_a_date_within_the_version_valid_on_another_date_passes(tmp_path: Path) -> None:
    """Some invoices are dated before their subscription starts: the link reaches no row, so none is covered."""

    def edit(namespace: Dict[str, Any]) -> None:
        namespace["emits"]["invoice"]["fidelity"]["columns"]["invoice_date"] = WIDE
        namespace["within"] = [ON_THE_LINK]

    layout, code, counted = _verified(
        tmp_path, _bundle(tmp_path, edit), "invoice", "within:subscription.paid_on"
    )
    reads = _reads(layout, "invoice", "paid_on")
    covered = [read for read in reads if read.valid is not None]
    assert 0 < len(covered) < len(reads) == ROWS
    assert all(read.inside(read.valid) for read in covered)
    assert not all(read.inside(read.first) for read in covered)
    assert counted == (len(covered), len(covered), True)
    assert code == 0


def test_a_date_within_a_version_two_links_away_passes(tmp_path: Path) -> None:
    def edit(namespace: Dict[str, Any]) -> None:
        namespace["within"] = [ON_THE_CHAIN]

    layout, code, counted = _verified(
        tmp_path, _bundle(tmp_path, edit), "payment", "within:invoice.subscription.booked_on"
    )
    reads = _reads(layout, "payment", "booked_on")
    assert len(reads) == ROWS and all(read.inside(read.valid) for read in reads)
    assert not all(read.inside(read.first) for read in reads)
    assert counted == (ROWS, ROWS, True)
    assert code == 0


def test_a_rule_that_reads_a_version_two_links_away_passes(tmp_path: Path) -> None:
    def edit(namespace: Dict[str, Any]) -> None:
        namespace["emits"]["payment"]["rules"] = [PLAN_THEN]

    layout, code, counted = _verified(tmp_path, _bundle(tmp_path, edit), "payment", PLAN_THEN["id"])
    reads = _reads(layout, "payment", "plan_then")
    assert all(read.valid is not None and read.value == read.valid["plan"] for read in reads)
    assert any(read.value != read.first["plan"] for read in reads)
    assert counted == (ROWS, ROWS, True)
    assert code == 0


def test_a_row_that_reaches_no_version_holds_its_sentinel(tmp_path: Path) -> None:
    """Some invoices are dated before their subscription starts, and a payment of one reads no plan."""

    def edit(namespace: Dict[str, Any]) -> None:
        namespace["emits"]["invoice"]["fidelity"]["columns"]["invoice_date"] = WIDE
        namespace["emits"]["payment"]["rules"] = [PLAN_THEN]
        namespace["links"] = [
            {"emit": "payment", "relationship": "invoice", "sentinels": {"plan_then": "none"}}
        ]

    layout, code, counted = _verified(
        tmp_path, _bundle(tmp_path, edit), "payment", "sentinel:invoice.plan_then"
    )
    unread = [read for read in _reads(layout, "payment", "plan_then") if read.valid is None]
    assert 0 < len(unread) < ROWS and {read.value for read in unread} == {"none"}
    assert counted == (len(unread), len(unread), True)
    assert code == 0
