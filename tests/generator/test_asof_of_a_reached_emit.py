# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The as-of entry of an emit a path only passes through (ADR 0017 section 8), at the level of the plans.

A payment reads ``invoice.sub.<column>``: the invoice holds the entry, the payment the rule. The rows are
made from one run root here, so the payments of an invoice with no rule and of one with a check can be
compared cell by cell. The runs of a whole bundle are ``tests/stages/test_asof_without_a_rule.py``'s.
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence, Tuple

import pytest

from flux_engine.generator.history import HistoryBinding
from flux_engine.generator.rows import GeneratorPlan, generate_row_slice, generate_rows
from flux_engine.seam.asof import AsOfEntry

from ._history_plans import plans_of
from .test_history_asof import (
    ASOF,
    EMIT,
    ENTITIES,
    INVOICES,
    ROWS,
    contract,
    date_range,
    entry_of,
    refusal,
    rows_of,
    valid_row,
)
from .test_history_layout import _column, _expose, _primary, _rel, root_for

pytestmark = pytest.mark.unit

PAYMENTS = 200
CHECK = {"id": "paid", "check": "i_id >= 0"}
READS = {"plan_then": "plan", "region_then": "region", "price_then": "price"}


def plans_with(
    *,
    ruled: bool = False,
    asof: Sequence[AsOfEntry] = (ASOF,),
    reads: Sequence[str] = tuple(READS),
    null_key: bool = True,
    linked_rows: bool = True,
) -> Dict[str, GeneratorPlan]:
    """The plans of the history, the invoice with no rule unless *ruled*, and the payment that reads."""
    document = contract()
    invoice = document["exposes"][1]
    del invoice["contract"]["invariants"]
    if ruled:
        invoice["contract"]["invariants"] = [CHECK]
    payment = _expose(
        "payment",
        [
            _column("p_id", "INT"),
            _column("p_invoice", "INT", False),
            *(_column(name, "INT" if name == "price_then" else "STRING", False) for name in reads),
        ],
        {
            **_primary("payment", "p_id"),
            "relationships": [_rel("invoice", "invoice", ["p_invoice"], ["i_id"], "many_to_one")],
        },
    )
    document["exposes"].append(payment)
    nulls = {"nullFraction": "0.2"} if null_key else {}
    declared: Dict[str, Tuple[Dict[str, Any], int]] = {
        EMIT: (
            {
                "plan": {"levels": {"a": "1", "b": "0", "c": "0"}},
                "region": {"levels": {"n": "0.5", "s": "0.5"}},
            },
            ROWS,
        ),
        "invoice": (
            {"i_date": date_range("DATE"), **({"i_sub": nulls} if nulls else {})},
            INVOICES,
        ),
        "payment": ({"p_invoice": nulls} if nulls else {}, PAYMENTS),
    }
    held = entry_of()

    def rules_for(expose_id: str) -> Dict[str, Any]:
        texts = [
            {
                "id": f"{name}_rule",
                "language": "flux-expr/2",
                "derive": name,
                "expr": f"invoice.sub.{READS[name]}",
            }
            for name in reads
        ]
        return {
            "history": (held,) if expose_id == EMIT else (),
            "asof": tuple(entry for entry in asof if entry.emit == expose_id),
            "history_emits": (EMIT,),
            "flux_rules": texts if expose_id == "payment" else None,
            **({} if linked_rows else {"lone_asof": ()}),
        }

    binding = {EMIT: HistoryBinding(held, ENTITIES, "valid_from", "valid_to")}
    return plans_of(document, declared, binding, emit=EMIT, rules_for=rules_for)


def test_a_payment_reads_the_version_valid_on_its_invoices_date() -> None:
    plans = plans_with()
    versions: Dict[Any, List[Dict[str, Any]]] = {}
    for row in rows_of(plans, EMIT):
        versions.setdefault(row["sub_id"], []).append(row)
    invoices = {row["i_id"]: row for row in rows_of(plans, "invoice")}
    seen = set()
    for payment in rows_of(plans, "payment"):
        invoice = invoices.get(payment["p_invoice"])
        version = None
        if invoice is None:
            seen.add("no invoice")
        elif invoice["i_sub"] is None:
            seen.add("no subscription")
        else:
            chain = versions[invoice["i_sub"]]
            version = valid_row(chain, invoice["i_date"], "nextStart")
            seen.add("no version" if version is None else chain.index(version) > 0)  # type: ignore[arg-type]
        for name, column in READS.items():
            assert payment[name] == (None if version is None else version[column])
    assert seen == {"no invoice", "no subscription", "no version", True, False}


def test_a_check_on_the_invoice_changes_no_row() -> None:
    bare, ruled = plans_with(), plans_with(ruled=True)
    for expose_id in (EMIT, "invoice", "payment"):
        assert rows_of(bare, expose_id) == rows_of(ruled, expose_id), expose_id


def test_a_slice_is_the_whole_tables_slice() -> None:
    plan, root = plans_with()["payment"], root_for()
    whole = generate_rows(plan, root=root)
    assert generate_row_slice(plan, 30, 90, root=root) == whole[30:90]


def test_the_invoices_plan_holds_the_entry_and_no_rule() -> None:
    plans = plans_with()
    rules = plans["invoice"].rules
    assert rules is not None and rules.only_dates and not rules.rules
    assert rules.as_document()["asOf"] == [{"relationship": "sub", "date": "i_date"}]
    ruled = plans_with(ruled=True)["invoice"].rules
    assert ruled is not None and not ruled.only_dates


def test_an_entry_no_rule_reads_through_leaves_no_rule_plan() -> None:
    plans = plans_with(reads=())
    assert plans["invoice"].rules is None
    assert plans["invoice"].digest() == plans_with(reads=(), asof=())["invoice"].digest()


def test_a_plan_recorded_without_the_entries_reads_the_version_the_key_picked() -> None:
    before = plans_with(reads=["region_then"], linked_rows=False)
    assert before["invoice"].rules is None
    assert before["invoice"].digest() != plans_with(reads=["region_then"])["invoice"].digest()
    unread = plans_with(reads=["region_then"], asof=())
    assert rows_of(before, "payment") == rows_of(unread, "payment")
    refusal(lambda: plans_with(linked_rows=False), "FLX-6106")


def test_without_an_entry_a_tracked_column_is_6106_and_names_the_invoices_link() -> None:
    message = refusal(lambda: plans_with(asof=()), "FLX-6106")
    assert "declare asOf for invoice.sub" in message
