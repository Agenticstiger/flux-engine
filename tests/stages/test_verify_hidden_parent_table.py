# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``verify`` scores the rules that do not read a hidden table (ADR 0024 section 3, EXPR-SPEC-2 section 9).

A run holds no rows of a hidden table, so a line that reads one cannot be scored: it is listed with
the table it reads, and every other rule of the expose is scored. One rule here is broken on every
row and reads the expose alone, so a run that is not scored would pass. The bundles have a line of
each kind that reads its parent's rows: the minimum and the condition of a ``counts`` entry, the
bound of a history by its parent's lifetime, a copy, a conditional link, a sentinel, a rule over a
path, an as-of link and the rows per parent of an association.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable, Dict, Set, Tuple

import pytest
import yaml

from flux_engine.core.digest import digest_of_contract
from flux_engine.seam.resolve import load_documents_exact
from flux_engine.stages.verify import verify

from ._fleet import run_bundle
from .test_associations_run import _bundle as memberships
from .test_history_parent_run import _bundle as fleet
from .test_sentinels_run import LINKS, _bundle_with

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
BROKEN = "holds_on_no_row"
#: The invoice's own children need its rows too, so this line goes where the invoice is hidden.
LINES_PER_INVOICE = "invoice_line.counts:invoice.minChildren"


def _hide(target: Path, contract_name: str, parent: str, child: str, check: str) -> None:
    """Hide *parent* and give *child* a limit of no row outside *check*."""
    path = target / contract_name
    contract = yaml.safe_load(path.read_text("utf-8"))
    (expose,) = [each for each in contract["exposes"] if each["exposeId"] == child]
    limit = {"id": BROKEN, "check": check, "mustBe": 0, "unit": "rows"}
    expose["contract"].setdefault("invariants", []).append(limit)
    path.write_text(yaml.safe_dump(contract, sort_keys=False), "utf-8")
    (document,) = load_documents_exact(path)
    digest = digest_of_contract(document, subject=f"contractDigest:{contract['id']}").value
    simulation = target / "simulation.flux.yml"
    written = yaml.safe_load(simulation.read_text("utf-8"))
    for emit in written["spec"]["emits"]:
        emit["provenance"]["contractDigest"] = digest
    written["extensions"]["com.agentics.flux/1"]["emits"][parent]["hidden"] = True
    simulation.write_text(yaml.safe_dump(written, sort_keys=False), "utf-8")


def _counts(tmp_path: Path, check: str = "total < 0") -> Path:
    target = tmp_path / "bundle"
    shutil.copytree(FIXTURES / "counts-invoices", target)
    _hide(target, "invoice-book.fluid.yml", "account", "invoice", check)
    return target


def _counted_children(tmp_path: Path, *, alone: bool = False) -> Path:
    """The accounts summarize their invoices, and the invoices are the hidden table.

    *alone* leaves the count as the one rule over the invoices: it reads no column of them.
    """
    target = tmp_path / "bundle"
    shutil.copytree(FIXTURES / "counts-invoices", target)
    path = target / "invoice-book.fluid.yml"
    contract = yaml.safe_load(path.read_text("utf-8"))
    (account,) = [each for each in contract["exposes"] if each["exposeId"] == "account"]
    account["contract"]["schema"] += [
        {"name": "invoice_count", "type": "INT", "required": True},
        {"name": "billed", "type": "DECIMAL(18,2)", "required": True},
    ]
    over = {"from": "invoice", "via": "account"}
    billed = {"function": "sum", "column": "total", **over, "ifNone": 0}
    account["contract"]["invariants"] = [
        {"id": "count", "derive": "invoice_count", "aggregate": {"function": "count", **over}},
        {"id": "sum", "derive": "billed", "aggregate": billed},
    ]
    if alone:
        del account["contract"]["schema"][-1], account["contract"]["invariants"][-1]
    path.write_text(yaml.safe_dump(contract, sort_keys=False), "utf-8")
    _hide(target, path.name, "invoice", "account", "status = 'none'")
    return target


def _lone_count(tmp_path: Path) -> Path:
    return _counted_children(tmp_path, alone=True)


def _lifetime(tmp_path: Path) -> Path:
    target = fleet(tmp_path)
    _hide(target, "vehicles.fluid.yml", "depot", "vehicle_version", "vehicle_id < 0")
    return target


def _links(tmp_path: Path) -> Path:
    target = _bundle_with(tmp_path, LINKS, "links")
    _hide(target, "store-star.fluid.yml", "account", "invoice", "i_amount < 0")
    return target


def _as_of(tmp_path: Path) -> Path:
    target = tmp_path / "bundle"
    shutil.copytree(FIXTURES / "history-asof", target)
    _hide(target, "subscriptions.fluid.yml", "subscription_version", "invoice", "invoice_id < 0")
    return target


def _association(tmp_path: Path) -> Path:
    target = memberships(tmp_path, "memberships")
    _hide(target, "store-star.fluid.yml", "club", "membership", "m_club = 'no club'")
    return target


#: For each bundle: the table with the broken line, the hidden table, every line of the run that needs
#: the hidden table, and the other lines of the first table, which all hold.
CASES: Dict[str, Tuple[Callable[[Path], Path], str, str, Set[str], Set[str]]] = {
    "counts": (
        _counts,
        "invoice",
        "account",
        {"invoice.counts:account.minChildren", "invoice.counts:account.parentWhen"},
        {"invoice_total", "invoice_line_count", "invoice_max_qty"},
    ),
    "parent-lifetime": (
        _lifetime,
        "vehicle_version",
        "depot",
        {"vehicle_version.history:min_children", "vehicle_version.history:within_parent"},
        {"history:no_gaps_no_overlap", "history:one_current"},
    ),
    "links-and-copies": (
        _links,
        "invoice",
        "account",
        {
            "invoice.account.region",
            "invoice.account.a_score",
            "invoice.link:account",
            "invoice.sentinel:account.region",
            "invoice.sentinel:account.a_score",
        },
        set(),
    ),
    "path-and-as-of": (
        _as_of,
        "invoice",
        "subscription_version",
        {"invoice.amount_of_plan", "invoice.asOf:subscription.invoice_date"},
        set(),
    ),
    "counted-children": (
        _counted_children,
        "account",
        "invoice",
        {"account.count", "account.sum", LINES_PER_INVOICE},
        set(),
    ),
    "lone-count": (
        _lone_count,
        "account",
        "invoice",
        {"account.count", LINES_PER_INVOICE},
        set(),
    ),
    "association": (
        _association,
        "membership",
        "club",
        {"membership.association:member,club.rows:club"},
        {"association:member,club.pairs", "association:member,club.rows:member"},
    ),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_only_the_lines_that_read_the_hidden_table_are_left_out(tmp_path: Path, case: str) -> None:
    build, child, parent, unscored, scored = CASES[case]
    target = build(tmp_path)
    layout = run_bundle(target, tmp_path / "state")
    result = verify(target, run_id=layout.run_id, state_dir=tmp_path / "state")
    rules = result.artifacts["rules"]
    met = {line["rule"]: line["met"] for line in rules["emits"][child]}
    assert met == {BROKEN: False, **dict.fromkeys(scored, True)}
    left_out = {line["rule"]: line["reason"] for line in rules["notScored"] if "rule" in line}
    assert set(left_out) == unscored
    assert all(f"the hidden table {parent};" in reason for reason in left_out.values())
    assert result.exit_code == 1 and f"rule {child}.{BROKEN}" in result.stdout + result.stderr


def test_a_run_whose_rules_hold_passes_beside_a_hidden_table(tmp_path: Path) -> None:
    target = _counts(tmp_path, "total >= 0")
    layout = run_bundle(target, tmp_path / "state")
    result = verify(target, run_id=layout.run_id, state_dir=tmp_path / "state")
    assert result.success, result.stdout + result.stderr
    assert result.stdout.splitlines()[0].endswith(" | 2 rules not scored")
