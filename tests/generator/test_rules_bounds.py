# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A bounds form that generates its column (EXPR-SPEC-2 section 6), on kernel 0.2.0.

A shop's returns name their sale (``tests/generator/_rule_worlds.py``). What is pinned:

* **Inside the interval.** Every value a bounds form draws lies in the interval its comparisons
  leave, over the row's own columns and over a link: an integer, a decimal at its scale, a date and
  a timestamp, with a strict comparison moving its bound one unit and two lower bounds taking the
  tighter.
* **The draw.** From levels, from bins, from a declared range, from nothing declared and from a
  bounded normal, on the stream and at the positions section 7 gives; with a ``distribution``, the
  value is the one :mod:`flux_engine.generator.relative_draw` draws for the same uniform.
* **Rows that cannot hold.** A NULL bound, crossed bounds or an interval the statistics weigh
  nothing in keep the value the column's own source drew, and are counted ``infeasible``; a NULL
  the column draws first stays.
* **Slicing.** The same rows for any cut of the table, and counts that add up.
* **Planning.** The plan lists a bounds form's comparisons, distribution and target, and only
  then; the refusals each carry their own code.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any, Dict, List, Mapping, Tuple

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.expr2.errors import Expr2Error
from flux_engine.generator.coverage import coverage_of_plan
from flux_engine.generator.dates import DatesTally
from flux_engine.generator.paths import CellStreams
from flux_engine.generator.relative_draw import (
    FORM_DAYS,
    FORM_DIFFERENCE,
    FORM_RATIO,
    Space,
    draw_relative,
    read_distribution,
)
from flux_engine.generator.rules import bundle_reference, new_tally, rule_reference

from ._rule_worlds import (
    RETURNS,
    SIM_ID,
    parents_of,
    return_statistics,
    returns_contract,
    root_for,
    rows_of,
    tables_of,
    world_plans,
)

pytestmark = pytest.mark.unit

CONTRACT_ID = "test.returns"

DAY = {"id": "day", "check": "r_day >= sale.s_sold + 4 AND r_day <= sale.s_sold + 180"}
QTY = {"id": "qty", "check": "r_qty >= 1 AND r_qty <= sale.s_qty"}
SHIP = {
    "id": "ship",
    "check": "r_ship >= 0 AND r_ship <= ROUND(r_qty * sale.s_price * 0.5, 2)",
}
WINDOW = {"id": "window", "check": "r_date >= sale.s_from AND r_date <= sale.s_to"}
OPENED = {"id": "opened", "check": "r_at >= sale.s_open AND r_at < sale.s_close"}
OWN = {"id": "own", "check": "r_x >= r_lo AND r_x <= r_hi"}
SETTINGS = {
    "day": {"generates": "r_day"},
    "qty": {"generates": "r_qty"},
    "ship": {"generates": "r_ship"},
    "window": {"generates": "r_date"},
    "opened": {"generates": "r_at"},
    "own": {"generates": "r_x"},
}


def refused(code: str, contract: Mapping[str, Any], **kwargs: Any) -> str:
    """The message of the refusal planning the contract earns, which must carry *code*."""
    with pytest.raises((Expr2Error, FluxError)) as caught:
        world_plans(contract, **kwargs)
    assert caught.value.code.code == code, str(caught.value)
    return str(caught.value)


@pytest.fixture(scope="module")
def world() -> Tuple[Dict[str, Any], Dict[str, List[Dict[str, Any]]], DatesTally]:
    contract = returns_contract([DAY, QTY, SHIP, WINDOW, OPENED, OWN])
    plans = world_plans(contract, settings=SETTINGS)
    root = root_for()
    tally = new_tally(plans["ret"])
    assert tally is not None
    tables = {
        "sale": rows_of(plans["sale"], root=root),
        "ret": rows_of(plans["ret"], root=root, tally=tally),
    }
    return plans, tables, tally


# ---------------------------------------------------------------------------
# Inside the interval
# ---------------------------------------------------------------------------


def test_every_value_lies_inside_its_interval_over_a_link(world: Any) -> None:
    _, tables, _ = world
    sales = parents_of(tables)
    spread = set()
    for row in tables["ret"]:
        parent = sales[row["r_sale"]]
        assert parent["s_sold"] + 4 <= row["r_day"] <= parent["s_sold"] + 180
        assert 1 <= row["r_qty"] <= parent["s_qty"]
        assert parent["s_from"] <= row["r_date"] <= parent["s_to"]
        assert parent["s_open"] <= row["r_at"] < parent["s_close"]
        assert row["r_lo"] <= row["r_x"] <= row["r_hi"]
        spread.add(row["r_day"] - parent["s_sold"])
    assert len(spread) > 100  # the value is drawn across the interval, not parked at an end


def test_a_decimal_is_written_at_its_scale_inside_its_interval(world: Any) -> None:
    _, tables, _ = world
    sales = parents_of(tables)
    values = set()
    for row in tables["ret"]:
        parent = sales[row["r_sale"]]
        value = row["r_ship"]
        assert isinstance(value, Decimal) and value.as_tuple().exponent == -2
        bound = (Decimal(row["r_qty"]) * parent["s_price"] * Decimal("0.5")).quantize(
            Decimal("0.01"), ROUND_HALF_UP
        )
        assert 0 <= value <= bound
        values.add(value)
    assert len(values) > 200


def test_a_date_and_a_timestamp_take_the_whole_interval(world: Any) -> None:
    _, tables, _ = world
    sales = parents_of(tables)
    days = {row["r_date"] - sales[row["r_sale"]]["s_from"] for row in tables["ret"]}
    assert isinstance(tables["ret"][0]["r_date"], date)
    assert min(days) <= timedelta(days=3) and max(days) >= timedelta(days=150)
    assert all(isinstance(row["r_at"], int) for row in tables["ret"])


def test_a_strict_comparison_moves_its_bound_one_unit() -> None:
    rule = {"id": "day", "check": "r_day > sale.s_sold AND r_day < sale.s_sold + 4"}
    tables = tables_of(
        world_plans(returns_contract([rule]), settings={"day": {"generates": "r_day"}})
    )
    sales = parents_of(tables)
    assert {row["r_day"] - sales[row["r_sale"]]["s_sold"] for row in tables["ret"]} == {1, 2, 3}
    reversed_text = {"id": "day", "check": "sale.s_sold + 4 > r_day AND sale.s_sold < r_day"}
    again = tables_of(
        world_plans(returns_contract([reversed_text]), settings={"day": {"generates": "r_day"}})
    )
    assert [row["r_day"] for row in again["ret"]] == [row["r_day"] for row in tables["ret"]]


def test_two_lower_bounds_take_the_tighter_one() -> None:
    rule = {"id": "day", "check": "r_day >= sale.s_sold + 7 AND r_day > sale.s_sold + 4"}
    tables = tables_of(
        world_plans(returns_contract([rule]), settings={"day": {"generates": "r_day"}})
    )
    sales = parents_of(tables)
    gaps = [row["r_day"] - sales[row["r_sale"]]["s_sold"] for row in tables["ret"]]
    assert min(gaps) >= 7  # the declared range, 1 to 1000, closes the open end


def test_a_when_leaves_the_other_rows_to_their_own_source() -> None:
    rule = {**OWN, "when": "r_note = 'a'"}
    own = tables_of(world_plans(returns_contract([{**OWN}]), settings=None))
    covered = tables_of(
        world_plans(returns_contract([rule]), settings={"own": {"generates": "r_x"}})
    )
    seen = {"a": 0, "b": 0}
    for row, plain in zip(covered["ret"], own["ret"], strict=True):
        seen[row["r_note"]] += 1
        if row["r_note"] == "a":
            assert row["r_lo"] <= row["r_x"] <= row["r_hi"]
        else:
            assert row["r_x"] == plain["r_x"]
    assert seen["a"] > 100 and seen["b"] > 100


# ---------------------------------------------------------------------------
# The draw, on the rule's stream
# ---------------------------------------------------------------------------


def _stream(row: int, rule_text: str, position: int) -> Any:
    return CellStreams(root_for(), SIM_ID, "ret").rule_stream_at(row, rule_text, position)


def test_a_column_that_declares_nothing_is_drawn_uniformly_at_position_one() -> None:
    statistics = return_statistics()
    del statistics["r_x"]
    plans = world_plans(
        returns_contract([OWN]), settings={"own": {"generates": "r_x"}}, statistics=statistics
    )
    rows = rows_of(plans["ret"])
    text = rule_reference(CONTRACT_ID, "own")
    for index, row in enumerate(rows[:200]):
        low, high = row["r_lo"], row["r_hi"]
        assert row["r_x"] == low + _stream(index, text, 1).bounded(high - low + 1)
    assert len({row["r_x"] for row in rows}) > 40


def test_a_declared_range_cuts_the_interval() -> None:
    narrower = return_statistics(r_x={"range": {"min": "30", "max": "40"}})
    plans = world_plans(
        returns_contract([OWN]), settings={"own": {"generates": "r_x"}}, statistics=narrower
    )
    values = {row["r_x"] for row in rows_of(plans["ret"])}
    assert values == set(range(30, 41))


def test_levels_inside_the_interval_are_drawn_by_their_weight() -> None:
    levels = {"5": "0.1", "15": "0.2", "30": "0.3", "65": "0.2", "90": "0.2"}
    plans = world_plans(
        returns_contract([OWN]),
        settings={"own": {"generates": "r_x"}},
        statistics=return_statistics(r_x={"levels": levels}),
        returns=2000,
    )
    rows = rows_of(plans["ret"])
    counts: Dict[int, int] = {}
    for row in rows:
        assert row["r_x"] in (15, 30, 65) and row["r_lo"] <= row["r_x"] <= row["r_hi"]
        counts[row["r_x"]] = counts.get(row["r_x"], 0) + 1
    assert set(counts) == {15, 30, 65}
    # 30 is inside for every row, 15 and 65 only for the rows whose bounds reach them.
    expected = 0.0
    for row in rows:
        inside = {
            level: weight
            for level, weight in ((15, 2), (30, 3), (65, 2))
            if row["r_lo"] <= level <= row["r_hi"]
        }
        expected += inside[30] / sum(inside.values())
    assert abs(counts[30] - expected) < 4 * (expected * (1 - expected / len(rows))) ** 0.5


def test_a_histogram_weighs_each_bin_by_its_share_of_values_inside() -> None:
    bins = {"bins": ["0", "50", "100"], "binWeights": ["1", "3"]}
    plans = world_plans(
        returns_contract([OWN]),
        settings={"own": {"generates": "r_x"}},
        statistics=return_statistics(r_x=bins),
        returns=3000,
    )
    rows = rows_of(plans["ret"])
    below = expected = variance = 0.0
    for row in rows:
        low, high = row["r_lo"], row["r_hi"]
        assert low <= row["r_x"] <= high
        # Bin 0 holds 0..49 and bin 1 holds 50..100: each keeps its weight times its values inside.
        left = 1 * (min(high, 49) - low + 1) / 50 if low <= 49 else 0
        right = 3 * (high - max(low, 50) + 1) / 51 if high >= 50 else 0
        share = left / (left + right)
        below += row["r_x"] < 50
        expected += share
        variance += share * (1 - share)
    assert abs(below - expected) < 4 * variance**0.5


def test_a_bounded_normal_is_truncated_to_the_interval() -> None:
    plans = world_plans(
        returns_contract([SHIP, QTY]),
        settings={"ship": {"generates": "r_ship"}, "qty": {"generates": "r_qty"}},
        statistics=return_statistics(r_ship={"range": {"min": "0", "max": "99"}}),
    )
    tables = tables_of(plans)
    sales = parents_of(tables)
    for row in tables["ret"]:
        bound = (Decimal(row["r_qty"]) * sales[row["r_sale"]]["s_price"] * Decimal("0.5")).quantize(
            Decimal("0.01"), ROUND_HALF_UP
        )
        assert 0 <= row["r_ship"] <= bound


def test_a_declared_distribution_is_the_draw_of_one_uniform_at_position_one() -> None:
    setting = {
        "of": "r_day - sale.s_sold",
        "bins": ["4", "30", "60", "90", "120", "150", "180"],
        "binWeights": ["12", "9", "7", "11", "6", "5"],
    }
    plans = world_plans(
        returns_contract([DAY]), settings={"day": {"generates": "r_day", "distribution": setting}}
    )
    tables = tables_of(plans)
    sales = parents_of(tables)
    dist = read_distribution(setting, where="test")
    space = Space("number", exponent=0, domain=(-(2**31), 2**31 - 1))
    text = rule_reference(CONTRACT_ID, "day")
    for index, row in enumerate(tables["ret"]):
        sold = sales[row["r_sale"]]["s_sold"]
        expected = draw_relative(
            dist,
            FORM_DIFFERENCE,
            sold,
            space,
            sold + 4,
            sold + 180,
            _stream(index, text, 1).uniform53(),
        )
        assert row["r_day"] == expected
    # The first bin, 4 to 29, weighs 12 of 50.
    first = sum(1 for row in tables["ret"] if row["r_day"] - sales[row["r_sale"]]["s_sold"] < 30)
    assert abs(first - 0.24 * RETURNS) < 4 * (RETURNS * 0.24 * 0.76) ** 0.5


def test_a_distribution_in_days_and_a_ratio_are_the_relative_draws_too() -> None:
    days = {
        "of": "DAYS_BETWEEN(sale.s_from, r_date)",
        "bins": ["0", "30", "90", "200"],
        "binWeights": ["2", "5", "1"],
    }
    ratio = {
        "of": "r_ship / sale.s_price",
        "bins": ["0", "0.5", "1", "2"],
        "binWeights": ["1", "2", "1"],
    }
    rules = [
        {"id": "window", "check": "r_date >= sale.s_from AND r_date <= sale.s_to"},
        {"id": "ship", "check": "r_ship >= 0 AND r_ship <= 99"},
    ]
    plans = world_plans(
        returns_contract(rules),
        settings={
            "window": {"generates": "r_date", "distribution": days},
            "ship": {"generates": "r_ship", "distribution": ratio},
        },
    )
    tables = tables_of(plans)
    sales = parents_of(tables)
    for index, row in enumerate(tables["ret"]):
        parent = sales[row["r_sale"]]
        low, high = parent["s_from"].toordinal(), parent["s_to"].toordinal()
        expected_day = draw_relative(
            read_distribution(days, where="t"),
            FORM_DAYS,
            low,
            Space("date"),
            low,
            high,
            _stream(index, rule_reference(CONTRACT_ID, "window"), 1).uniform53(),
        )
        assert row["r_date"].toordinal() == expected_day
        units = draw_relative(
            read_distribution(ratio, where="t"),
            FORM_RATIO,
            Fraction(parent["s_price"]) * 100,
            Space("number", exponent=-2, domain=(-(10**10) + 1, 10**10 - 1)),
            0,
            9900,
            _stream(index, rule_reference(CONTRACT_ID, "ship"), 1).uniform53(),
        )
        assert row["r_ship"] == Decimal(units).scaleb(-2)


def test_a_flux_side_rule_keys_its_stream_by_bundle_and_id() -> None:
    assert bundle_reference("x") == '["bundle","x"]'
    assert rule_reference("c", "x") == '["contract","c","x"]'


# ---------------------------------------------------------------------------
# Rows that cannot hold
# ---------------------------------------------------------------------------


def _own_values(
    plans_kwargs: Mapping[str, Any], contract: Mapping[str, Any]
) -> List[Dict[str, Any]]:
    """The ret rows with the rule only checked: what each column's own source draws."""
    plain = {key: value for key, value in plans_kwargs.items() if key != "settings"}
    return rows_of(world_plans(contract, settings=None, **plain)["ret"])


def test_crossed_bounds_keep_the_columns_own_value_and_are_counted() -> None:
    rule = {"id": "own", "check": "r_x >= r_hi AND r_x <= r_lo"}
    contract = returns_contract([rule])
    plans = world_plans(contract, settings={"own": {"generates": "r_x"}})
    tally = new_tally(plans["ret"])
    assert tally is not None
    rows = rows_of(plans["ret"], tally=tally)
    assert [row["r_x"] for row in rows] == [row["r_x"] for row in _own_values({}, contract)]
    assert tally.rules_document() == {
        "own": {"held": 0, "drawn": 0, "infeasible": RETURNS, "notViolated": 0}
    }
    assert not tally.dated and tally.as_document() == {}


def test_a_declared_range_that_misses_the_interval_leaves_no_weight() -> None:
    statistics = return_statistics(r_x={"range": {"min": "0", "max": "5"}})
    contract = returns_contract([OWN])
    plans = world_plans(contract, settings={"own": {"generates": "r_x"}}, statistics=statistics)
    rows = rows_of(plans["ret"])
    assert all(row["r_x"] <= 5 for row in rows)  # its own source's draw
    assert [row["r_x"] for row in rows] == [
        row["r_x"] for row in _own_values({"statistics": statistics}, contract)
    ]


def test_a_null_link_leaves_the_value_its_own_source_drew() -> None:
    statistics = return_statistics(r_sale={"nullFraction": "0.2"})
    contract = returns_contract([DAY])
    plans = world_plans(contract, settings={"day": {"generates": "r_day"}}, statistics=statistics)
    tally = new_tally(plans["ret"])
    assert tally is not None
    tables = {
        "sale": rows_of(plans["sale"]),
        "ret": rows_of(plans["ret"], tally=tally),
    }
    sales = parents_of(tables)
    own = _own_values({"statistics": statistics}, contract)
    unlinked = 0
    for row, plain in zip(tables["ret"], own, strict=True):
        if row["r_sale"] is None:
            unlinked += 1
            assert row["r_day"] == plain["r_day"]
        else:
            assert sales[row["r_sale"]]["s_sold"] + 4 <= row["r_day"]
    counted = tally.rules_document()["day"]
    assert counted["infeasible"] == unlinked > 80
    assert counted["held"] == RETURNS - unlinked


def test_a_null_the_column_draws_first_stays() -> None:
    statistics = return_statistics(
        r_day={"range": {"min": "1", "max": "1000"}, "nullFraction": "0.15"}
    )
    contract = returns_contract([{**DAY, "mustBeLessOrEqualTo": 1000}])
    plans = world_plans(contract, settings={"day": {"generates": "r_day"}}, statistics=statistics)
    tables = tables_of(plans)
    sales = parents_of(tables)
    own = _own_values({"statistics": statistics}, contract)
    nulls = 0
    for row, plain in zip(tables["ret"], own, strict=True):
        if plain["r_day"] is None:
            nulls += 1
            assert row["r_day"] is None
        else:
            assert sales[row["r_sale"]]["s_sold"] + 4 <= row["r_day"]
    assert nulls > 50


# ---------------------------------------------------------------------------
# Slicing and counts
# ---------------------------------------------------------------------------


def test_the_same_rows_for_any_slicing_and_the_counts_add_up(world: Any) -> None:
    plans, tables, tally = world
    plan = plans["ret"]
    root = root_for()
    cut = 217
    first, second = new_tally(plan), new_tally(plan)
    assert first is not None and second is not None
    joined = rows_of(plan, 0, cut, root=root, tally=first) + rows_of(
        plan, cut, plan.rows, root=root, tally=second
    )
    assert joined == tables["ret"]
    total = DatesTally.merged([first, second])
    assert total.rules_document() == tally.rules_document()
    assert not total.dated
    for counted in tally.rules_document().values():
        assert sum(counted.values()) == RETURNS


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


def test_the_plan_lists_the_comparisons_and_the_distribution_only_for_a_bounds_form() -> None:
    setting = {"of": "r_day - sale.s_sold", "bins": ["4", "180"], "binWeights": ["1"]}
    plans = world_plans(
        returns_contract([DAY, {"id": "other", "check": "r_x >= 1 AND r_x <= 2"}]),
        settings={"day": {"generates": "r_day", "distribution": setting}},
    )
    documents = {rule["id"]: rule for rule in plans["ret"].as_document()["rules"]["rules"]}
    assert documents["day"]["bounds"] == [[">=", "sale.s_sold + 4"], ["<=", "sale.s_sold + 180"]]
    assert documents["day"]["distribution"] == {
        "of": "r_day - sale.s_sold",
        "bins": ["4", "180"],
        "binWeights": ["1"],
        "closed": "lower",
    }
    assert "target" not in documents["day"]
    assert set(documents["other"]) == {"id", "form", "text", "column", "when", "band", "order"}


def test_a_bounds_column_declaring_nothing_is_covered_by_its_rule() -> None:
    statistics = return_statistics()
    del statistics["r_x"]
    plans = world_plans(
        returns_contract([OWN]), settings={"own": {"generates": "r_x"}}, statistics=statistics
    )
    coverage = {row.column: row.decided_by for row in coverage_of_plan(plans["ret"]).columns}
    assert coverage["r_x"] == "rule"


def test_kernel_0_1_0_refuses_a_bounds_form_and_says_which_kernel_generates_it() -> None:
    for rule, column in ((OWN, "r_x"), (DAY, "r_day")):
        message = refused(
            "FLX-6210",
            returns_contract([rule]),
            settings={rule["id"]: {"generates": column}},
            counter_based=False,
        )
        assert "Kernel 0.2.0 generates" in message


def test_kernel_0_1_0_refuses_a_bounds_form_before_it_reads_the_column_s_type() -> None:
    # Under kernel 0.1.0 a bounds form that names its column is refused as it was before
    # 0.2.0 generated one, whatever the column; under 0.2.0 a text column is not one it draws.
    note = {"id": "note", "check": "r_note >= 'a' AND r_note <= 'b'"}
    settings = {"note": {"generates": "r_note"}}
    message = refused("FLX-6210", returns_contract([note]), settings=settings, counter_based=False)
    assert "Kernel 0.2.0 generates" in message
    assert "STRING" in refused("FLX-6202", returns_contract([note]), settings=settings)


def test_a_malformed_distribution_is_refused() -> None:
    good = {"of": "r_day - sale.s_sold", "bins": ["4", "180"], "binWeights": ["1"]}
    contract = returns_contract([DAY])

    def settings(**changes: Any) -> Dict[str, Any]:
        merged = {**good, **changes}
        return {"day": {"generates": "r_day", "distribution": merged}}

    refused("FLX-6202", contract, settings=settings(bins=["180", "4"]))
    refused("FLX-6202", contract, settings=settings(binWeights=["1", "2"]))
    refused("FLX-6202", contract, settings=settings(closed="middle"))
    refused("FLX-6202", contract, settings={"day": {"generates": "r_day", "distribution": "x"}})
    refused("FLX-3105", contract, settings=settings(extra="1"))
    # `of` is none of the three forms, reads the column in p, or does not suit the column.
    refused("FLX-6202", contract, settings=settings(of="sale.s_sold - r_day"))
    refused("FLX-6202", contract, settings=settings(of="r_day * 2"))
    refused("FLX-6202", contract, settings=settings(of="r_day - r_day"))
    refused("FLX-6202", contract, settings=settings(of="r_day - (sale.s_sold + r_day)"))
    refused("FLX-6202", contract, settings=settings(of="DAYS_BETWEEN(sale.s_from, r_day)"))
    refused("FLX-6202", contract, settings=settings(of=7))


def test_a_distribution_is_for_a_bounds_form_that_generates() -> None:
    setting = {"of": "r_day - sale.s_sold", "bins": ["4", "180"], "binWeights": ["1"]}
    derive = {"id": "r", "derive": "r_x", "expr": "r_lo + 1"}
    refused("FLX-6202", returns_contract([derive]), settings={"r": {"distribution": setting}})
    difference = {"id": "r", "check": "r_qty = DAYS_BETWEEN(sale.s_from, r_date)"}
    refused(
        "FLX-6202",
        returns_contract([difference]),
        settings={"r": {"generates": "r_date", "distribution": setting}},
    )
    refused("FLX-6202", returns_contract([DAY]), settings={"day": {"distribution": setting}})
    dependency = {"id": "r", "dependency": {"from": ["r_lo"], "to": ["r_hi"]}}
    refused("FLX-6202", returns_contract([dependency]), settings={"r": {"distribution": setting}})


@pytest.mark.parametrize(
    ("column", "type_", "low", "high"),
    [
        pytest.param("r_s", "STRING", "'a'", "'z'", id="a-string"),
        pytest.param("r_f", "FLOAT", "r_lo", "r_hi", id="a-float"),
        pytest.param("r_d", "DECIMAL", "r_lo", "r_hi", id="a-decimal-with-no-scale"),
    ],
)
def test_a_column_a_bounds_form_cannot_generate_is_refused(
    column: str, type_: str, low: str, high: str
) -> None:
    rule = {"id": "r", "check": f"{column} >= {low} AND {column} <= {high}"}
    contract = returns_contract(
        [rule], extra_columns=[{"name": column, "type": type_, "required": False}]
    )
    message = refused("FLX-6202", contract, settings={"r": {"generates": column}})
    assert column in message


def test_a_key_or_a_foreign_key_is_still_refused() -> None:
    rule = {"id": "r", "check": "r_sale >= 'a' AND r_sale <= 'z'"}
    message = refused("FLX-6210", returns_contract([rule]), settings={"r": {"generates": "r_sale"}})
    assert "foreign key" in message
    rule = {"id": "r", "check": "r_id >= 'a' AND r_id <= 'z'"}
    refused("FLX-6210", returns_contract([rule]), settings={"r": {"generates": "r_id"}})


def test_an_interval_open_on_one_side_over_a_column_that_declares_nothing_is_refused() -> None:
    statistics = return_statistics()
    del statistics["r_x"]
    one_sided = {"id": "r", "check": "r_x >= r_lo"}
    message = refused(
        "FLX-6205",
        returns_contract([one_sided]),
        settings={"r": {"generates": "r_x"}},
        statistics=statistics,
    )
    assert "r_x" in message
    two_lower = {"id": "r", "check": "r_x >= r_lo AND r_x > r_hi"}
    refused(
        "FLX-6205",
        returns_contract([two_lower]),
        settings={"r": {"generates": "r_x"}},
        statistics=statistics,
    )
    # A declared range closes the open side.
    world_plans(returns_contract([one_sided]), settings={"r": {"generates": "r_x"}})


def test_a_family_the_draw_does_not_take_is_refused_naming_it() -> None:
    message = refused(
        "FLX-6210",
        returns_contract([OWN]),
        settings={"own": {"generates": "r_x"}},
        statistics=return_statistics(r_x={"mean": "5"}),
    )
    assert "rate" in message


def test_a_generated_column_cannot_read_itself_in_its_bounds_or_its_when() -> None:
    reads_itself = {"id": "r", "check": "r_x >= r_lo AND r_x <= r_x + 3"}
    refused("FLX-6202", returns_contract([reads_itself]), settings={"r": {"generates": "r_x"}})
    reads_it_in_when = {**OWN, "when": "r_x IS NOT NULL"}
    refused(
        "FLX-6202", returns_contract([reads_it_in_when]), settings={"own": {"generates": "r_x"}}
    )
    no_comparison = {"id": "r", "check": "r_lo <= r_hi"}
    refused("FLX-6202", returns_contract([no_comparison]), settings={"r": {"generates": "r_x"}})


def test_a_bounds_form_that_reads_another_row_is_refused() -> None:
    rule = {"id": "r", "check": "r_x >= r_lo AND r_x <= COUNT(CHILDREN.ret)"}
    with pytest.raises((Expr2Error, FluxError)):
        world_plans(returns_contract([rule]), settings={"r": {"generates": "r_x"}})


def test_two_sources_for_one_column_are_refused() -> None:
    derive = {"id": "d", "derive": "r_x", "expr": "r_lo"}
    refused("FLX-6203", returns_contract([OWN, derive]), settings={"own": {"generates": "r_x"}})


def test_a_bounds_form_over_a_cycle_of_columns_is_refused() -> None:
    first = {"id": "a", "check": "r_lo >= r_x AND r_lo <= r_x + 3"}
    second = {"id": "b", "check": "r_x >= r_lo AND r_x <= r_lo + 3"}
    refused(
        "FLX-6208",
        returns_contract([first, second]),
        settings={"a": {"generates": "r_lo"}, "b": {"generates": "r_x"}},
    )


def test_the_flux_side_key_of_a_rule_is_the_bundle_id() -> None:
    plans = world_plans(
        returns_contract(),
        flux_rules=[
            {
                "id": "own_x",
                "language": "flux-expr/3",
                "derive": "r_x",
                "expr": "EXTRACT(DAY FROM sale.s_from)",
                "mustBeBetween": [10, 30],
                "unit": "percent",
                "target": "20",
            }
        ],
    )
    (rule,) = plans["ret"].rules.rules  # type: ignore[union-attr]
    assert rule.target == "20" and rule.origin == "bundle"
    assert plans["ret"].rules.reference(rule) == '["bundle","own_x"]'  # type: ignore[union-attr]


def test_a_column_drawn_jointly_is_refused_whatever_the_rule_draws_from() -> None:
    # A rule that overwrote a column drawn through a copula or an exact allocation would break
    # that joint draw, so the refusal comes before a distribution setting is read.
    from types import SimpleNamespace

    from flux_engine.generator.relative_draw import FORM_DIFFERENCE, read_distribution
    from flux_engine.generator.rule_draws import compile_value_draw

    setting = {"of": "c - plot.p", "bins": ["0", "10"], "binWeights": ["1"]}
    distribution = (read_distribution(setting, where="rule 'r'"), FORM_DIFFERENCE)
    for joint, named in (({"copula": object()}, "copula"), ({"allocated_rows": 5}, "allocation")):
        plan = SimpleNamespace(**{"copula": None, "allocated_rows": None, **joint})
        with pytest.raises(Expr2Error) as caught:
            compile_value_draw(
                "r", "c", plan, None, distribution=distribution, closed=True  # type: ignore[arg-type]
            )
        assert caught.value.code.code == "FLX-6210" and named in str(caught.value)


def test_a_required_column_a_bounds_form_generates_still_declares_its_draw() -> None:
    # A row the rule leaves, where its `when` is not TRUE or its interval is empty, keeps the
    # column's own value: a column that may be NULL may declare none, a required one may not.
    rule = {"id": "r", "check": "r_req >= r_lo AND r_req <= r_hi", "when": "r_lo IS NOT NULL"}
    settings = {"r": {"generates": "r_req"}}
    for required, refused_code in ((True, "FLX-3402"), (False, None)):
        contract = returns_contract(
            [rule], extra_columns=[{"name": "r_req", "type": "INT", "required": required}]
        )
        if refused_code is None:
            world_plans(contract, settings=settings)
        else:
            assert "r_req" in refused(refused_code, contract, settings=settings)
