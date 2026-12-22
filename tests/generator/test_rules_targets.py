# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A rule that generates a share of violating rows (EXPR-SPEC-2 section 7), on kernel 0.2.0.

A rule whose band is a ``percent`` band of positive width is generated at a target: the share of
covered rows that violate it, the rule's FLUX setting ``target`` or the middle of its band. What is
pinned, over a few thousand returns of a small shop (``tests/generator/_rule_worlds.py``):

* **The share.** The violating share is near the target, within four binomial standard deviations,
  for a ``derive``, a difference form and a bounds form, own row and over a link.
* **NULLs first.** Where a column keeps the NULL its own draw made, those rows count towards the
  target: ``(t - n) / (1 - n)`` of the rows that hold a value are drawn, and none when ``t`` is not
  above ``n``. A column an own-row rule overwrites takes the target as it is.
* **What a violating row holds.** A value the rule does not hold for, the first of 16 candidates at
  the positions section 7 gives, else the fixed order, else the holding value (``notViolated``).
* **The counts.** Each row of a rule is ``held``, ``drawn``, ``infeasible`` or ``notViolated``, and
  slices add up.
* **Planning.** A target is strictly inside a ``percent`` band of positive width (``FLX-6204``), a
  column with no statistics has no candidates (``FLX-6205``), and kernel 0.1.0 stays ``FLX-6210``.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List, Mapping, Tuple

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.core.rng import bernoulli
from flux_engine.expr2.errors import Expr2Error
from flux_engine.generator import rows as generator_rows
from flux_engine.generator.dates import DatesTally
from flux_engine.generator.paths import CellStreams
from flux_engine.generator.rows import GeneratorPlan
from flux_engine.generator.rules import bundle_reference, new_tally, rule_reference

from ._rule_worlds import (
    SIM_ID,
    parents_of,
    return_statistics,
    returns_contract,
    root_for,
    rows_of,
    world_plans,
)

pytestmark = pytest.mark.unit

CONTRACT_ID = "test.returns"
ROWS = 3000

BETWEEN = {"mustBeBetween": [10, 30], "unit": "percent"}
PLAIN = {"id": "share", "derive": "r_x", "expr": "r_lo * 2"}
SHARE = {**PLAIN, **BETWEEN}
OWN = {"id": "own", "check": "r_x >= r_lo AND r_x <= r_hi", **BETWEEN}
DAY = {
    "id": "day",
    "check": "r_day >= sale.s_sold + 4 AND r_day <= sale.s_sold + 180",
    "mustBeBetween": [20, 40],
    "unit": "percent",
}
DUE = {
    "id": "due",
    "check": "r_qty = DAYS_BETWEEN(sale.s_from, r_date)",
    "mustBeBetween": [5, 15],
    "unit": "percent",
}


def refused(code: str, contract: Mapping[str, Any], **kwargs: Any) -> str:
    with pytest.raises((Expr2Error, FluxError)) as caught:
        world_plans(contract, **kwargs)
    assert caught.value.code.code == code, str(caught.value)
    return str(caught.value)


def counted(
    contract: Mapping[str, Any],
    settings: Mapping[str, Any],
    *,
    statistics: Any = None,
    **kwargs: Any,
) -> Tuple[GeneratorPlan, List[Dict[str, Any]], Dict[str, Dict[str, int]], Dict[str, Any]]:
    """The returns' plan, rows and per-rule counts, and the sales by id."""
    plans = world_plans(contract, settings=settings, statistics=statistics, returns=ROWS, **kwargs)
    root = root_for()
    tally = new_tally(plans["ret"])
    assert tally is not None
    sales = parents_of({"sale": rows_of(plans["sale"], root=root)})
    rows = rows_of(plans["ret"], root=root, tally=tally)
    return plans["ret"], rows, tally.rules_document(), sales


def near(count: int, share: float, total: int = ROWS) -> bool:
    """Whether *count* is within four binomial standard deviations of *share* of *total*."""
    return abs(count - share * total) <= 4 * (total * share * (1 - share)) ** 0.5


# ---------------------------------------------------------------------------
# The share of violating rows
# ---------------------------------------------------------------------------


def test_the_violating_share_of_a_derive_is_near_its_target() -> None:
    _, rows, counts, _ = counted(returns_contract([SHARE]), {"share": {"target": "20"}})
    violating = sum(1 for row in rows if row["r_x"] != row["r_lo"] * 2)
    assert near(violating, 0.2)
    assert counts == {
        "share": {"held": ROWS - violating, "drawn": violating, "infeasible": 0, "notViolated": 0}
    }


def test_no_target_means_the_middle_of_the_band() -> None:
    for band, middle in (
        (BETWEEN, "20"),
        ({"mustBeLessOrEqualTo": 10, "unit": "percent"}, "5"),
        ({"mustBeLessThan": 3, "unit": "percent"}, "1.5"),
        ({"mustBeGreaterThan": 90, "unit": "percent"}, "95"),
        ({"mustBeBetween": [0.5, 1.25], "unit": "percent"}, "0.875"),
    ):
        plans = world_plans(returns_contract([{**PLAIN, **band}]), settings=None)
        (rule,) = plans["ret"].rules.rules  # type: ignore[union-attr]
        assert rule.target is not None and Decimal(rule.target) == Decimal(middle), band
    plan, rows, _, _ = counted(returns_contract([SHARE]), None)  # type: ignore[arg-type]
    assert near(sum(1 for row in rows if row["r_x"] != row["r_lo"] * 2), 0.2)


def test_a_rule_with_a_band_that_allows_no_violation_keeps_its_plan_and_rows() -> None:
    plain = PLAIN
    for band in (
        {},
        {"mustBeLessOrEqualTo": 10},
        {"mustBeBetween": [1, 9], "unit": "rows"},
        {"mustBe": 2, "unit": "percent"},
    ):
        plans = world_plans(returns_contract([{**plain, **band}]), settings=None)
        (document,) = plans["ret"].as_document()["rules"]["rules"]
        assert "target" not in document
        assert new_tally(plans["ret"]) is None
        assert all(row["r_x"] == row["r_lo"] * 2 for row in rows_of(plans["ret"]))


def test_a_difference_form_and_a_bounds_form_over_a_link_hit_their_targets() -> None:
    contract = returns_contract([DAY, DUE])
    settings = {
        "day": {"generates": "r_day", "target": "30"},
        "due": {"generates": "r_date", "target": "10"},
    }
    _, rows, counts, sales = counted(contract, settings)
    outside = sum(
        1
        for row in rows
        if not sales[row["r_sale"]]["s_sold"] + 4
        <= row["r_day"]
        <= sales[row["r_sale"]]["s_sold"] + 180
    )
    assert near(outside, 0.3)
    assert counts["day"]["drawn"] == outside and counts["day"]["held"] == ROWS - outside
    off = sum(
        1 for row in rows if (row["r_date"] - sales[row["r_sale"]]["s_from"]).days != row["r_qty"]
    )
    assert near(off, 0.1)
    assert counts["due"]["drawn"] == off
    assert counts["due"]["infeasible"] == 0


def test_a_bounds_form_without_a_band_is_counted_and_never_violated() -> None:
    plain = {"id": "own", "check": "r_x >= r_lo AND r_x <= r_hi"}
    _, rows, counts, _ = counted(returns_contract([plain]), {"own": {"generates": "r_x"}})
    assert all(row["r_lo"] <= row["r_x"] <= row["r_hi"] for row in rows)
    assert counts == {"own": {"held": ROWS, "drawn": 0, "infeasible": 0, "notViolated": 0}}


# ---------------------------------------------------------------------------
# NULLs come first
# ---------------------------------------------------------------------------

#: A copy of the sale's quantity, whose own draw can be NULL (a rule over a link keeps it).
COPY = {
    "id": "copy",
    "derive": "r_x",
    "expr": "sale.s_qty",
    "mustBeBetween": [40, 60],
    "unit": "percent",
}


def test_nulls_the_column_draws_first_count_towards_the_target() -> None:
    statistics = return_statistics(r_x={"range": {"min": "0", "max": "100"}, "nullFraction": "0.2"})
    _, rows, counts, sales = counted(
        returns_contract([COPY]), {"copy": {"target": "50"}}, statistics=statistics
    )
    valued = [row for row in rows if row["r_x"] is not None]
    nulls = ROWS - len(valued)
    assert near(nulls, 0.2)
    # t = 50, n = 20: (50 - 20) / (100 - 20) = 37.5 percent of the rows that hold a value.
    drawn = sum(1 for row in valued if row["r_x"] != sales[row["r_sale"]]["s_qty"])
    covered = len(valued)
    assert abs(drawn - 0.375 * covered) <= 4 * (covered * 0.375 * 0.625) ** 0.5
    assert counts["copy"]["drawn"] == drawn
    assert counts["copy"]["held"] + counts["copy"]["drawn"] == covered
    # The rows the check counts: a NULL where the value is not counts as violating.
    assert near(nulls + drawn, 0.5)


def test_a_target_that_the_nulls_alone_make_draws_no_violation() -> None:
    statistics = return_statistics(r_x={"range": {"min": "0", "max": "100"}, "nullFraction": "0.2"})
    copy = {**COPY, "mustBeBetween": [10, 30]}
    _, rows, counts, sales = counted(
        returns_contract([copy]), {"copy": {"target": "15"}}, statistics=statistics
    )
    valued = [row for row in rows if row["r_x"] is not None]
    assert all(row["r_x"] == sales[row["r_sale"]]["s_qty"] for row in valued)
    assert counts["copy"] == {"held": len(valued), "drawn": 0, "infeasible": 0, "notViolated": 0}


def test_an_own_row_rule_overwrites_the_columns_nulls_so_the_target_is_not_adjusted() -> None:
    statistics = return_statistics(r_x={"range": {"min": "0", "max": "100"}, "nullFraction": "0.2"})
    _, rows, counts, _ = counted(
        returns_contract([SHARE]), {"share": {"target": "20"}}, statistics=statistics
    )
    assert all(row["r_x"] is not None for row in rows)
    assert near(counts["share"]["drawn"], 0.2)
    assert sum(counts["share"].values()) == ROWS


# ---------------------------------------------------------------------------
# What a violating row holds
# ---------------------------------------------------------------------------


def _candidates(plan: GeneratorPlan, row: int, text: str, first: int) -> List[Any]:
    streams = CellStreams(root_for(), SIM_ID, "ret")
    step = generator_rows.candidate_calls(plan.column_plan("r_x"))
    return [
        generator_rows._cell_on_stream(
            plan.column_plan("r_x"),
            streams.rule_stream_at(row, text, first + j * step),
            skip_null=True,
        )
        for j in range(16)
    ]


def test_the_hold_draw_is_position_zero_and_a_candidate_sits_at_one_plus_v_plus_j_m() -> None:
    plan, rows, _, _ = counted(returns_contract([SHARE]), {"share": {"target": "20"}})
    text = rule_reference(CONTRACT_ID, "share")
    streams = CellStreams(root_for(), SIM_ID, "ret")
    for index, row in enumerate(rows):
        holds = bernoulli(streams.rule_stream_at(index, text, 0), Decimal("0.8"))
        value = row["r_lo"] * 2
        assert (row["r_x"] == value) is holds
        if not holds:
            # A derive's value takes no position: candidate 0 is at position 1.
            first = next(c for c in _candidates(plan, index, text, 1) if c != value)
            assert row["r_x"] == first


def test_a_bounds_forms_candidates_start_after_its_value() -> None:
    plan, rows, _, _ = counted(
        returns_contract([OWN]), {"own": {"generates": "r_x", "target": "20"}}
    )
    text = rule_reference(CONTRACT_ID, "own")
    streams = CellStreams(root_for(), SIM_ID, "ret")
    violating = 0
    for index, row in enumerate(rows):
        low, high = row["r_lo"], row["r_hi"]
        if bernoulli(streams.rule_stream_at(index, text, 0), Decimal("0.8")):
            assert row["r_x"] == low + streams.rule_stream_at(index, text, 1).bounded(
                high - low + 1
            )
            continue
        violating += 1
        # The value is one `bounded` call at position 1, so candidate 0 is at position 2.
        first = next(c for c in _candidates(plan, index, text, 2) if not low <= c <= high)
        assert row["r_x"] == first
    assert near(violating, 0.2)


def test_a_histogram_value_takes_two_positions_before_the_candidates() -> None:
    bins = {"bins": ["0", "50", "100"], "binWeights": ["1", "3"]}
    plan, rows, _, _ = counted(
        returns_contract([OWN]),
        {"own": {"generates": "r_x", "target": "20"}},
        statistics=return_statistics(r_x=bins),
    )
    text = rule_reference(CONTRACT_ID, "own")
    streams = CellStreams(root_for(), SIM_ID, "ret")
    for index, row in enumerate(rows):
        low, high = row["r_lo"], row["r_hi"]
        if bernoulli(streams.rule_stream_at(index, text, 0), Decimal("0.8")):
            assert low <= row["r_x"] <= high
        else:
            first = next(c for c in _candidates(plan, index, text, 3) if not low <= c <= high)
            assert row["r_x"] == int(first)


def test_when_every_candidate_holds_the_fixed_order_gives_the_first_value_that_violates() -> None:
    # Level y has no weight, so every candidate is x, which is the value: the declared order decides.
    always_x = {"id": "share", "derive": "r_note", "expr": "'x'", **BETWEEN}
    statistics = return_statistics(r_note={"levels": {"x": "1", "y": "0"}})
    _, rows, counts, _ = counted(
        returns_contract([always_x]), {"share": {"target": "25"}}, statistics=statistics
    )
    assert {row["r_note"] for row in rows} == {"x", "y"}
    drawn = sum(1 for row in rows if row["r_note"] == "y")
    assert near(drawn, 0.25) and counts["share"]["drawn"] == drawn


def test_when_no_value_violates_the_row_keeps_its_holding_value_and_is_not_violated() -> None:
    always_x = {"id": "share", "derive": "r_note", "expr": "'x'", **BETWEEN}
    statistics = return_statistics(r_note={"levels": {"x": "1"}})
    _, rows, counts, _ = counted(
        returns_contract([always_x]), {"share": {"target": "25"}}, statistics=statistics
    )
    assert {row["r_note"] for row in rows} == {"x"}
    assert counts["share"]["drawn"] == 0
    assert near(counts["share"]["notViolated"], 0.25)
    assert sum(counts["share"].values()) == ROWS


def test_a_range_end_is_the_fixed_order_when_the_candidates_all_hold() -> None:
    # The range holds one value, which the rule gives: no candidate and no end differs.
    statistics = return_statistics(r_x={"range": {"min": "40", "max": "40"}})
    rule = {"id": "share", "derive": "r_x", "expr": "40", **BETWEEN}
    _, rows, counts, _ = counted(
        returns_contract([rule]), {"share": {"target": "20"}}, statistics=statistics
    )
    assert {row["r_x"] for row in rows} == {40}
    assert near(counts["share"]["notViolated"], 0.2)


def test_a_flux_side_derive_keys_its_stream_by_its_bundle_id() -> None:
    flux = {
        "id": "own_x",
        "language": "flux-expr/3",
        "derive": "r_x",
        "expr": "EXTRACT(DAY FROM sale.s_from) + r_lo",
        "mustBeBetween": [10, 30],
        "unit": "percent",
        "target": "20",
    }
    plans = world_plans(returns_contract(), flux_rules=[flux], returns=ROWS)
    plan = plans["ret"]
    root = root_for()
    sales = parents_of({"sale": rows_of(plans["sale"], root=root)})
    rows = rows_of(plan, root=root)
    streams = CellStreams(root, SIM_ID, "ret")
    violating = 0
    for index, row in enumerate(rows):
        value = sales[row["r_sale"]]["s_from"].day + row["r_lo"]
        holds = bernoulli(
            streams.rule_stream_at(index, bundle_reference("own_x"), 0), Decimal("0.8")
        )
        assert (row["r_x"] == value) is holds
        violating += not holds
    assert near(violating, 0.2)


# ---------------------------------------------------------------------------
# Counts and slices
# ---------------------------------------------------------------------------


def test_the_same_rows_and_counts_for_any_slicing() -> None:
    contract = returns_contract([SHARE, DAY])
    plans = world_plans(
        contract,
        settings={"share": {"target": "20"}, "day": {"generates": "r_day", "target": "30"}},
        returns=900,
    )
    plan = plans["ret"]
    root = root_for()
    whole = new_tally(plan)
    assert whole is not None
    rows = rows_of(plan, root=root, tally=whole)
    parts = [new_tally(plan) for _ in range(3)]
    joined: List[Dict[str, Any]] = []
    for tally, (start, stop) in zip(parts, ((0, 301), (301, 302), (302, 900)), strict=True):
        assert tally is not None
        joined += rows_of(plan, start, stop, root=root, tally=tally)
    assert joined == rows
    merged = DatesTally.merged([part for part in parts if part is not None])
    assert merged.rules_document() == whole.rules_document()
    assert all(sum(found.values()) == 900 for found in whole.rules_document().values())


def test_the_counts_follow_the_rows_a_slice_makes() -> None:
    plans = world_plans(
        returns_contract([SHARE]), settings={"share": {"target": "20"}}, returns=900
    )
    tally = new_tally(plans["ret"])
    assert tally is not None
    rows_of(plans["ret"], 100, 400, tally=tally)
    assert sum(tally.rules_document()["share"].values()) == 300


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


def test_a_target_must_lie_strictly_inside_a_percent_band_of_positive_width() -> None:
    contract = returns_contract([SHARE])
    for target in ("10", "30", "5", "35", "0", "100"):
        message = refused("FLX-6204", contract, settings={"share": {"target": target}})
        assert "'ret'" in message and "'share'" in message and "mustBeBetween" in message
    world_plans(contract, settings={"share": {"target": "10.5"}})
    world_plans(contract, settings={"share": {"target": "29.999"}})


def test_a_band_past_0_or_100_percent_is_cut_to_the_shares_a_run_can_have() -> None:
    # A share of rows lies between 0 and 100 percent, so the band's range is cut there: its
    # middle is the middle of what is left, a target outside it is refused, and a band that
    # leaves no share at all is refused at plan time rather than when a row is drawn.
    for band, middle in (
        ({"mustBeLessThan": 300, "unit": "percent"}, "50"),
        ({"mustBeBetween": [50, 300], "unit": "percent"}, "75"),
        ({"mustBeBetween": [-10, 5], "unit": "percent"}, "2.5"),
    ):
        plans = world_plans(returns_contract([{**PLAIN, **band}]), settings=None)
        (rule,) = plans["ret"].rules.rules  # type: ignore[union-attr]
        assert rule.target is not None and Decimal(rule.target) == Decimal(middle), band
    below = {**PLAIN, "mustBeBetween": [-20, -10], "unit": "percent"}
    assert "between 0 and 100 percent" in refused("FLX-6204", returns_contract([below]))
    over = returns_contract([{**PLAIN, "mustBeLessThan": 150, "unit": "percent"}])
    refused("FLX-6204", over, settings={"share": {"target": "120"}})


def test_a_target_needs_a_band_of_percent_of_positive_width() -> None:
    plain = {"id": "share", "derive": "r_x", "expr": "r_lo * 2"}
    for band in (
        {},
        {"mustBeBetween": [10, 30]},
        {"mustBe": 2, "unit": "percent"},
        {"mustBeLessOrEqualTo": 0, "unit": "percent"},
        {"mustBeLessOrEqualTo": 10, "unit": "rows"},
    ):
        message = refused(
            "FLX-6204", returns_contract([{**plain, **band}]), settings={"share": {"target": "5"}}
        )
        assert "'share'" in message and "band" in message
    for rule in (
        {"id": "own", "check": "r_x >= r_lo AND r_x <= r_hi"},
        {"id": "own", "check": "r_x >= r_lo AND r_x <= r_hi", "mustBeBetween": [1, 2]},
    ):
        refused(
            "FLX-6204",
            returns_contract([rule]),
            settings={"own": {"generates": "r_x", "target": "1.5"}},
        )
    dependency = {"id": "dep", "dependency": {"from": ["r_lo"], "to": ["r_hi"]}}
    refused("FLX-6204", returns_contract([dependency]), settings={"dep": {"target": "5"}})


def test_a_target_is_a_finite_decimal_written_as_a_string() -> None:
    for target in (20, 2.5, "twenty", "NaN", "Infinity", True, ["20"]):
        refused("FLX-3105", returns_contract([SHARE]), settings={"share": {"target": target}})
    flux = {
        "id": "own_x",
        "language": "flux-expr/3",
        "derive": "r_x",
        "expr": "EXTRACT(DAY FROM sale.s_from)",
        "mustBeBetween": [10, 30],
        "unit": "percent",
        "target": 20,
    }
    refused("FLX-3105", returns_contract(), flux_rules=[flux])


def test_a_flux_side_target_is_read_against_its_band() -> None:
    flux = {
        "id": "own_x",
        "language": "flux-expr/3",
        "derive": "r_x",
        "expr": "EXTRACT(DAY FROM sale.s_from)",
        "mustBeBetween": [10, 30],
        "unit": "percent",
        "target": "40",
    }
    refused("FLX-6204", returns_contract(), flux_rules=[flux])
    refused(
        "FLX-6202", returns_contract(), flux_rules=[{**flux, "target": "20", "distribution": {}}]
    )
    check = {
        "id": "c",
        "language": "flux-expr/3",
        "check": "EXTRACT(DAY FROM sale.s_from) > 0",
        "target": "20",
    }
    refused("FLX-6202", returns_contract(), flux_rules=[check])


def test_a_target_on_a_column_with_no_statistics_is_refused() -> None:
    statistics = return_statistics()
    del statistics["r_x"]
    refused(
        "FLX-6205",
        returns_contract([SHARE]),
        settings={"share": {"target": "20"}},
        statistics=statistics,
    )
    refused(
        "FLX-6205",
        returns_contract([OWN]),
        settings={"own": {"generates": "r_x", "target": "20"}},
        statistics=statistics,
    )
    # Without a target the same column plans: it holds the value its rule gives, and draws nothing.
    plain = {"id": "share", "derive": "r_x", "expr": "r_lo * 2"}
    world_plans(returns_contract([plain]), settings=None, statistics=statistics)


def test_a_target_on_a_column_drawn_given_another_is_refused() -> None:
    statistics = return_statistics(
        r_x={"given": "r_note", "levelWeightsGiven": {"a": {"1": "1"}, "b": {"1": "1"}}}
    )
    refused(
        "FLX-6210",
        returns_contract([SHARE]),
        settings={"share": {"target": "20"}},
        statistics=statistics,
    )


def test_kernel_0_1_0_keeps_a_percent_band_of_positive_width_refused() -> None:
    for rule, settings in (
        (SHARE, None),
        (DUE, {"due": {"generates": "r_date"}}),
    ):
        message = refused(
            "FLX-6210", returns_contract([rule]), settings=settings, counter_based=False
        )
        assert "Kernel 0.2.0 generates" in message


@pytest.mark.parametrize(
    "setting",
    [
        {"target": "20"},
        {"generates": "r_date", "target": "20"},
        {"generates": "r_date", "distribution": {"of": "DAYS_BETWEEN(sale.s_from, r_date)"}},
    ],
)
def test_kernel_0_1_0_reads_no_target_and_no_distribution(setting: Dict[str, Any]) -> None:
    # Both are kernel 0.2.0's settings: under 0.1.0 they are unknown keys, as they always were.
    rule = SHARE if "generates" not in setting else DUE
    message = refused(
        "FLX-3105",
        returns_contract([rule]),
        settings={rule["id"]: setting},
        counter_based=False,
    )
    assert "under kernel 0.1.0" in message


def test_a_summary_a_window_and_a_dependency_keep_their_refusal() -> None:
    children = {
        "id": "n",
        "derive": "r_x",
        "aggregate": {"function": "count", "from": "ret", "via": "sale"},
        "mustBeBetween": [10, 30],
        "unit": "percent",
    }
    refused("FLX-6210", returns_contract([children]), settings=None)
    dependency = {
        "id": "dep",
        "dependency": {"from": ["r_lo"], "to": ["r_hi"]},
        "mustBeGreaterThan": 5,
        "unit": "percent",
    }
    refused("FLX-6210", returns_contract([dependency]), settings=None)
    rank = {
        "id": "rank",
        "language": "flux-expr/3",
        "derive": "r_x",
        "expr": "ROW_NUMBER() OVER (PARTITION BY sale ORDER BY r_id)",
        "mustBeBetween": [10, 30],
        "unit": "percent",
    }
    refused("FLX-6210", returns_contract(), flux_rules=[rank])


def test_a_target_is_kept_in_the_plan_and_in_the_digest() -> None:
    low = world_plans(returns_contract([SHARE]), settings={"share": {"target": "15"}})["ret"]
    high = world_plans(returns_contract([SHARE]), settings={"share": {"target": "25"}})["ret"]
    assert low.as_document()["rules"]["rules"][0]["target"] == "15"
    assert low.digest() != high.digest()
    unset = world_plans(returns_contract([SHARE]), settings=None)["ret"]
    assert unset.as_document()["rules"]["rules"][0]["target"] == "20"
