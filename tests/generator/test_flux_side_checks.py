# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A FLUX-side ``check`` whose ``generates`` names a column (EXPR-SPEC-2 sections 1, 6 and 7).

A contract's check and a FLUX-side one generate by the same rules, so the first tests write one text
on both sides and compare the rows cell by cell: ``ADD_DAYS`` is in FLUID SQL/1 and is an extension
of flux-expr/3, so such a text is legal on either side. The two rules draw on streams keyed apart,
by the contract's id and by the bundle, so the comparison gives the FLUX-side rule the contract
rule's key; one test then draws a value from the FLUX-side key itself.

The next tests read what a contract cannot: a chain of links, and ``EXTRACT``. The last ones hold
every refusal, a window over siblings among them, which no contract text can hold.
"""

from __future__ import annotations

import pickle
from datetime import timedelta
from typing import Any, Dict, List, Mapping, Optional, Tuple

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.core.seedtree import derive_root, digest_bytes
from flux_engine.expr2.errors import Expr2Error
from flux_engine.generator import rules as rules_module
from flux_engine.generator.paths import CellStreams
from flux_engine.generator.rules import (
    bundle_reference,
    declared_not_generated,
    model_from_contract,
    new_tally,
    rule_reference,
)

from . import test_rules_over_links as chain
from ._rule_worlds import (
    SIM_ID,
    parents_of,
    return_statistics,
    returns_contract,
    root_for,
    rows_of,
    world_plans,
)
from .test_flux_side_rules import _versioned

pytestmark = pytest.mark.unit

CONTRACT_ID = "test.returns"
_LAG = {"of": "DAYS_BETWEEN(sale.s_from, r_date)", "bins": ["0", "10", "40", "90"]}


def _band(low: int, high: int) -> Dict[str, Any]:
    return {"mustBeBetween": [low, high], "unit": "percent"}


#: Each a rule both sides can write, and the FLUX settings that generate its column.
SAME: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]] = {
    "a-date-in-an-interval": (
        {"check": "r_date >= sale.s_from AND r_date <= ADD_DAYS(sale.s_from, 30)"},
        {"generates": "r_date"},
    ),
    "a-strict-bound-written-first": (
        {"check": "ADD_DAYS(sale.s_from, 1) < r_date AND r_date < sale.s_to"},
        {"generates": "r_date"},
    ),
    "a-when-over-the-row-and-a-link": (
        {
            "check": "r_date >= sale.s_from AND r_date <= ADD_DAYS(sale.s_from, 30)",
            "when": "r_lo > 14 AND sale.s_qty > 4",
        },
        {"generates": "r_date"},
    ),
    "a-whole-number": (
        {"check": "r_qty >= 1 AND r_qty <= EXTENDED(sale.s_qty)"},
        {"generates": "r_qty"},
    ),
    "a-timestamp": (
        {
            "check": "r_at >= sale.s_open AND r_at < sale.s_close",
            "when": "ADD_DAYS(sale.s_from, 1) < sale.s_to",
        },
        {"generates": "r_at"},
    ),
    "a-distribution": (
        {"check": "r_date >= sale.s_from AND r_date <= ADD_DAYS(sale.s_from, 90)"},
        {"generates": "r_date", "distribution": {**_LAG, "binWeights": ["6", "3", "1"]}},
    ),
    "a-distribution-from-a-moved-date": (
        {"check": "r_date >= sale.s_from AND r_date <= sale.s_to"},
        {
            "generates": "r_date",
            "distribution": {
                "of": "DAYS_BETWEEN(ADD_DAYS(sale.s_from, 5), r_date)",
                "bins": ["0", "10", "40"],
                "binWeights": ["1", "3"],
            },
        },
    ),
    "a-share-of-violations": (
        {
            "check": "r_date >= sale.s_from AND r_date <= ADD_DAYS(sale.s_from, 30)",
            **_band(10, 30),
        },
        {"generates": "r_date", "target": "25"},
    ),
    "a-difference": (
        {"check": "DAYS_BETWEEN(ADD_DAYS(sale.s_from, 2), r_date) = r_lo"},
        {"generates": "r_date"},
    ),
    "a-difference-the-other-way-at-the-middle-of-its-band": (
        {"check": "r_lo = DAYS_BETWEEN(r_date, ADD_DAYS(sale.s_to, 2))", **_band(10, 30)},
        {"generates": "r_date"},
    ),
}
# ``EXTENDED(x)`` stands for x plus two, written with a date move so that the text has an extension.
_EXTENDED = "sale.s_qty + DAYS_BETWEEN(sale.s_from, ADD_DAYS(sale.s_from, 2))"


def _text(rule: Mapping[str, Any]) -> Dict[str, Any]:
    return {**rule, "check": rule["check"].replace("EXTENDED(sale.s_qty)", _EXTENDED)}


def _made(plans: Mapping[str, Any]) -> Tuple[List[Dict[str, Any]], Any]:
    tally = new_tally(plans["ret"])
    return rows_of(plans["ret"], tally=tally), None if tally is None else tally.rules_document()


@pytest.mark.parametrize("name", list(SAME))
def test_both_sides_of_one_text_make_the_same_cells(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rule, setting = SAME[name]
    rule = _text(rule)
    contract = world_plans(returns_contract([{"id": "same", **rule}]), settings={"same": setting})
    monkeypatch.setattr(
        rules_module, "bundle_reference", lambda rule_id: rule_reference(CONTRACT_ID, rule_id)
    )
    flux = world_plans(
        returns_contract(),
        flux_rules=[{"id": "same", "language": "flux-expr/3", **rule, **setting}],
    )
    wanted, counted = _made(contract)
    found, found_counts = _made(flux)
    column = setting["generates"]
    untouched = rows_of(world_plans(returns_contract())["ret"])
    assert [row[column] for row in wanted] != [row[column] for row in untouched]
    assert found == wanted
    assert found_counts == counted
    of_contract, of_flux = (
        plans["ret"].as_document()["rules"]["rules"] for plans in (contract, flux)
    )
    assert of_flux == [{**of_contract[0], "origin": "bundle", "language": "flux-expr/3"}]


def test_a_flux_side_check_draws_on_the_stream_of_its_bundle_id() -> None:
    statistics = {name: block for name, block in return_statistics().items() if name != "r_x"}
    rule = {
        "id": "day_cap",
        "language": "flux-expr/3",
        "check": "r_x >= 1 AND r_x <= EXTRACT(DAY FROM sale.s_from)",
        "generates": "r_x",
    }
    plans = world_plans(returns_contract(), statistics=statistics, flux_rules=[rule])
    root = root_for()
    sales = parents_of({"sale": rows_of(plans["sale"], root=root)})
    streams = CellStreams(root, SIM_ID, "ret")
    for index, row in enumerate(rows_of(plans["ret"], root=root)):
        last = sales[row["r_sale"]]["s_from"].day
        stream = streams.rule_stream_at(index, bundle_reference("day_cap"), 1)
        assert row["r_x"] == 1 + stream.bounded(last)


# ---------------------------------------------------------------------------
# A chain of links, which a contract cannot write
# ---------------------------------------------------------------------------

_SINCE = {
    "id": "due_after_since",
    "language": "flux-expr/2",
    "check": "i_due >= account.customer.cu_since AND i_due <= account.customer.cu_until",
    "generates": "i_due",
}


def _chain(rule: Mapping[str, Any], **kwargs: Any) -> Dict[str, Any]:
    """Customer, account and invoice, the customer with two dates, and *rule* on the invoice."""
    contract = chain.chain_contract()
    contract["exposes"][0]["contract"]["schema"] += [
        chain._column("cu_since", "DATE", False),
        chain._column("cu_until", "DATE", False),
    ]
    declared = chain.statistics()
    declared["customer"][0].update(
        cu_since={"range": {"min": "2026-01-01", "max": "2026-12-31"}},
        cu_until={"range": {"min": "2027-06-01", "max": "2027-12-31"}},
    )
    return chain.plans_of(contract, flux_rules=[rule], declared=declared, **kwargs)


def _linked(plans: Mapping[str, Any]) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """Each invoice that names an account, with the customer of that account."""
    root = chain.root_for()
    tables = {name: rows_of(plan, root=root) for name, plan in plans.items()}
    customers = {row["cu_id"]: row for row in tables["customer"]}
    accounts = {row["a_id"]: row for row in tables["account"]}
    return [
        (row, customers[accounts[row["i_account"]]["a_customer"]])
        for row in tables["invoice"]
        if row["i_account"] is not None
    ]


def test_a_date_is_drawn_between_two_dates_two_links_away() -> None:
    linked = _linked(_chain(_SINCE))
    for invoice, customer in linked:
        assert customer["cu_since"] <= invoice["i_due"] <= customer["cu_until"]
    assert len({invoice["i_due"] for invoice, _ in linked}) > len(linked) // 2


def test_a_difference_counts_from_a_date_two_links_away() -> None:
    rule = {**_SINCE, "check": "i_duration = DAYS_BETWEEN(account.customer.cu_since, i_due)"}
    for invoice, customer in _linked(_chain(rule)):
        assert invoice["i_due"] == customer["cu_since"] + timedelta(days=invoice["i_duration"])


@pytest.mark.parametrize("check", [_SINCE["check"], "i_due >= DATE '2026-01-01'"])
def test_a_distribution_is_relative_to_a_date_two_links_away(check: str) -> None:
    # The second check is one a contract can write: the chain is in the distribution alone.
    rule = {
        **_SINCE,
        "check": check,
        "distribution": {
            "of": "DAYS_BETWEEN(account.customer.cu_since, i_due)",
            "bins": ["0", "10", "20", "30"],
            "binWeights": ["1", "0", "1"],
        },
    }
    lags = [(row["i_due"] - customer["cu_since"]).days for row, customer in _linked(_chain(rule))]
    assert all(0 <= lag < 10 or 20 <= lag <= 30 for lag in lags)
    assert min(lags) < 10 and max(lags) >= 20


def test_the_plan_lists_the_chain_and_a_slice_or_a_pickled_plan_makes_the_same_rows() -> None:
    plans = _chain(_SINCE)
    plan = plans["invoice"]
    (listed,) = plan.as_document()["rules"]["rules"]
    assert listed["paths"] == [["account", "customer"]]
    assert (listed["origin"], listed["language"]) == ("bundle", "flux-expr/2")
    assert listed["bounds"] == [
        [">=", "account.customer.cu_since"],
        ["<=", "account.customer.cu_until"],
    ]
    root = chain.root_for()
    whole = rows_of(plan, root=root)
    assert rows_of(plan, 0, 130, root=root) + rows_of(plan, 130, root=root) == whole
    assert rows_of(pickle.loads(pickle.dumps(plans))["invoice"], root=root) == whole


# ---------------------------------------------------------------------------
# What is refused
# ---------------------------------------------------------------------------

_DAY_CAP = {
    "id": "day_cap",
    "language": "flux-expr/3",
    "check": "r_x >= 1 AND r_x <= EXTRACT(DAY FROM sale.s_from)",
    "generates": "r_x",
}


def refused(code: str, *flux: Mapping[str, Any], **kwargs: Any) -> str:
    contract = kwargs.pop("contract", None) or returns_contract()
    with pytest.raises((Expr2Error, FluxError)) as caught:
        world_plans(contract, flux_rules=[dict(rule) for rule in flux], **kwargs)
    assert caught.value.code.code == code, str(caught.value)
    return str(caught.value)


_WINDOW = "ROW_NUMBER() OVER (PARTITION BY sale ORDER BY r_id)"
_SIBLINGS = "LAG(r_x) OVER (PARTITION BY sale ORDER BY r_id)"


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param({"check": f"r_x >= 1 AND r_x <= {_WINDOW}"}, id="a-window-in-a-bound"),
        pytest.param({"when": f"{_WINDOW} > 1"}, id="a-window-in-the-when"),
        pytest.param(
            {
                "check": f"DAYS_BETWEEN(sale.s_from, r_date) = {_WINDOW}",
                "generates": "r_date",
            },
            id="a-window-in-a-difference",
        ),
    ],
)
def test_a_window_over_siblings_is_refused_wherever_the_check_holds_it(
    changed: Mapping[str, Any],
) -> None:
    refused("FLX-6210", {**_DAY_CAP, **changed})


def test_a_window_in_the_distribution_is_refused() -> None:
    setting = {"of": f"r_x - {_WINDOW}", "bins": ["0", "10"], "binWeights": ["1"]}
    refused("FLX-6202", {**_DAY_CAP, "distribution": setting})


def test_a_check_that_reads_its_own_column_through_a_window_is_refused() -> None:
    refused("FLX-6202", {**_DAY_CAP, "check": f"r_x >= 1 AND r_x <= {_SIBLINGS}"})


def test_a_column_of_a_kind_no_bounds_form_draws_is_refused() -> None:
    contract = returns_contract(extra_columns=[chain._column("r_s", "STRING", False)])
    rule = {**_DAY_CAP, "check": "r_s >= 'a' AND r_s <= 'y' || 'z'", "generates": "r_s"}
    assert "'STRING'" in refused("FLX-6202", rule, contract=contract)


@pytest.mark.parametrize("history", [False, True], ids=["versioned", "a-history"])
def test_the_previous_version_is_refused_on_a_history_s_emit_too(history: bool) -> None:
    model = model_from_contract(_versioned())
    reader = rules_module._Reader(model, "v", {}, counter_based=True, history=history)
    rule = {
        "id": "r",
        "language": "flux-expr/2",
        "check": "b >= previous.b AND b <= previous.b + 3",
        "generates": "b",
    }
    with pytest.raises(Expr2Error) as caught:
        reader.flux_rule(rule)
    assert caught.value.code.code == "FLX-6210", str(caught.value)


def test_children_are_refused_on_the_parent() -> None:
    rule = {
        "id": "many",
        "language": "flux-expr/2",
        "check": "a_score >= 1 AND a_score <= COUNT(CHILDREN.invoice)",
        "generates": "a_score",
    }
    with pytest.raises(Expr2Error) as caught:
        chain.plans_of(chain.chain_contract(), flux_rules=[rule], flux_on="account")
    assert caught.value.code.code == "FLX-6210"


@pytest.mark.parametrize(
    ("changed", "code"),
    [
        pytest.param({"generates": "nowhere"}, "FLX-6113", id="no-such-column"),
        pytest.param({"generates": 5}, "FLX-3105", id="a-column-that-is-no-text"),
        pytest.param({"generates": ""}, "FLX-3105", id="an-empty-column"),
        pytest.param({"generates": None}, "FLX-3105", id="a-null-column"),
        pytest.param({"generates": "r_lo"}, "FLX-6202", id="a-column-the-check-does-not-bound"),
        pytest.param(
            {"check": "r_x <> EXTRACT(DAY FROM sale.s_from)"}, "FLX-6202", id="another-form"
        ),
        pytest.param(
            {"check": "r_x >= 1 AND r_x <= EXTRACT(DAY FROM sale.s_from) + r_x"},
            "FLX-6202",
            id="a-bound-that-reads-the-column",
        ),
        pytest.param({"when": "r_x > 3"}, "FLX-6202", id="a-when-that-reads-the-column"),
        pytest.param({"target": "20"}, "FLX-6204", id="a-target-with-no-band"),
        pytest.param({**_band(10, 30), "target": "40"}, "FLX-6204", id="a-target-off-its-band"),
        pytest.param(
            {
                "check": "MONTHS_BETWEEN(ADD_DAYS(sale.s_from, 1), r_date) = 2",
                "generates": "r_date",
            },
            "FLX-6210",
            id="a-difference-in-months",
        ),
        pytest.param(
            {
                "check": "DAYS_BETWEEN(ADD_DAYS(sale.s_from, 1), r_date) = 2",
                "generates": "r_date",
                "distribution": {**_LAG, "binWeights": ["1", "1", "1"]},
            },
            "FLX-6202",
            id="a-distribution-on-a-difference",
        ),
        pytest.param({"check": "r_x >= r_lo AND r_x <= r_hi"}, "FLX-6209", id="no-extension"),
        pytest.param({"generates": "r_sale"}, "FLX-6202", id="a-foreign-key-it-does-not-bound"),
    ],
)
def test_a_flux_side_check_earns_the_refusal_a_contract_s_does(
    changed: Mapping[str, Any], code: str
) -> None:
    refused(code, {**_DAY_CAP, **changed})


def test_a_check_that_names_no_column_still_generates_nothing() -> None:
    plain = {key: value for key, value in _DAY_CAP.items() if key != "generates"}
    with_rule = world_plans(returns_contract(), flux_rules=[plain])["ret"]
    without = world_plans(returns_contract())["ret"]
    assert rows_of(with_rule) == rows_of(without)
    (listed,) = with_rule.as_document()["rules"]["rules"]
    assert listed["column"] is None and "bounds" not in listed

    def not_generated(rule: Mapping[str, Any]) -> List[str]:
        found = declared_not_generated(
            contract_document=returns_contract(),
            expose_id="ret",
            settings=None,
            flux_rules=[rule],
            counter_based=True,
            has_fidelity=True,
        )
        return [item.locator for item in found]

    assert not_generated(plain) == ["bundle.rules.day_cap"]
    assert not_generated(_DAY_CAP) == []
    for setting in ({"target": "20"}, {"distribution": {}}):
        assert "generates nothing" in refused("FLX-6202", {**plain, **setting})


def test_kernel_0_1_0_refuses_a_bounds_form_and_makes_a_difference_over_the_row() -> None:
    assert "0.2.0" in refused("FLX-6210", _DAY_CAP, counter_based=False)
    rule = {
        "id": "moved",
        "language": "flux-expr/3",
        "check": "DAYS_BETWEEN(DATE '2026-01-01', r_date) = EXTRACT(DAY FROM DATE '2026-03-09')",
        "generates": "r_date",
    }
    rows = rows_of(
        world_plans(returns_contract(), flux_rules=[rule], counter_based=False)["ret"],
        stop=5,
        root=derive_root(digest_bytes("sha256:" + "b" * 64), 5),
    )
    assert {row["r_date"].isoformat() for row in rows} == {"2026-01-10"}
    linked = {**rule, "check": "DAYS_BETWEEN(ADD_DAYS(sale.s_from, 1), r_date) = 2"}
    assert "0.2.0" in refused("FLX-6210", linked, counter_based=False)


def test_two_sources_and_a_contract_rule_of_the_same_id_are_refused() -> None:
    own: Dict[str, Any] = {"id": "own", "check": "r_x >= r_lo AND r_x <= r_hi"}
    settings: Optional[Dict[str, Any]] = {"own": {"generates": "r_x"}}
    refused("FLX-6203", _DAY_CAP, contract=returns_contract([own]), settings=settings)


def test_an_id_is_shared_only_where_a_run_does_not_count_both_rules_by_it() -> None:
    quantity = {"id": "day_cap", "check": "r_qty >= 1 AND r_qty <= sale.s_qty"}
    contract, settings = returns_contract([quantity]), {"day_cap": {"generates": "r_qty"}}
    derive = {
        "id": "day_cap",
        "language": "flux-expr/3",
        "derive": "r_x",
        "expr": "EXTRACT(DAY FROM sale.s_from)",
    }
    shared = {**derive, **_band(10, 30)}
    for counted in (_DAY_CAP, shared):
        assert "'day_cap'" in refused("FLX-6201", counted, contract=contract, settings=settings)
    plain = {key: value for key, value in _DAY_CAP.items() if key != "generates"}
    for rule in (plain, derive):
        world_plans(contract, settings=settings, flux_rules=[rule])
    # The invariant generates nothing, so a run counts one rule by the id.
    world_plans(contract, flux_rules=[_DAY_CAP])
