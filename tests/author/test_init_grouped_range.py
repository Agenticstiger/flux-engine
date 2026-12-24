# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` holds a grouped draw to the contract's range, and scores no histogram it cannot meet.

ADR 0014, amendment of 2026-12-24. A number column's own bins are clipped to its contract's range.
Pinned here, through ``run_init`` and a verified run: the bins a column takes from a grouped histogram
are clipped too, each group keeping its weights inside; a group with no record inside draws evenly; a
range that leaves out most of the published records leaves the histogram property out, with the
reason, and the run verifies; a grouped draw inside the range and a property within its margin keep
what they had.
"""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from flux_engine.author import bundle as author
from flux_engine.author.columns import ColumnContext, ColumnPlan, PropertyPlan
from flux_engine.author.range_held import _is_missed, _statistic_of, hold_given_bins
from flux_engine.author.ranges import parse_range
from flux_engine.seam.contract import CompiledColumn, parse_logical_type
from flux_engine.stages.run import run

from . import test_init_from_profile as orders

pytestmark = pytest.mark.integration

ROWS = 2000
LEFT_OUT = "no draw inside it meets the published histogram within its margin"
CUT = "its bins are cut at the range"


def _sized(rows: int) -> Dict[str, Any]:
    return {"sampleSize": {"min": rows, "max": rows}, "disclosure": "acro-default"}


def _histogram(edges: List[str], groups: Dict[str, List[int]], by: str = "") -> Dict[str, Any]:
    """The items counted over *edges*, in one group or by the levels of *by*."""
    found: Dict[str, Any] = {
        "definition": "marginalHistogram/1",
        "bins": edges,
        **_sized(sum(map(sum, groups.values()))),
        "groups": [
            {"group": name, "k": sum(counts), "binCounts": counts, "status": "F"}
            for name, counts in groups.items()
        ],
    }
    return {**found, "groupBy": by} if by else found


def _bundle(
    tmp_path: Path,
    constraint: Optional[str],
    edges: List[str],
    by_kind: Optional[Dict[str, List[int]]],
    counts: Optional[List[int]] = None,
    rows: int = ROWS,
    declared: str = "int",
) -> Tuple[Any, Dict[str, Any], List[Any]]:
    """What ``init`` says of the orders' items under *constraint*, their block, and the run's items."""
    items: Dict[str, Any] = {"name": "items", "type": declared, "required": True}
    if constraint is not None:
        items["validationRules"] = [{"type": "range", "constraint": constraint}]
    contract = orders._orders_contract(
        tmp_path, [{"name": "kind", "type": "string", "required": True}, items]
    )
    groups = by_kind or {"a": [0], "b": [0]}
    own = counts or [sum(column) for column in zip(*groups.values(), strict=True)]
    half = rows // 2
    kind = {
        "definition": "levelHistogram/1",
        "levels": ["a", "b"],
        **_sized(rows),
        "groups": [{"group": "", "k": rows, "levelCounts": [half, half], "status": "F"}],
    }
    statistics = [_histogram(edges, {"": own})]
    if by_kind is not None:
        statistics.append(_histogram(edges, by_kind, "kind"))
    profile = orders._orders_profile(
        tmp_path,
        rows,
        {
            "kind": {"domain": "category", "statistics": [kind]},
            "items": {"domain": "number", "statistics": statistics},
        },
    )
    result = orders._init(tmp_path / "bundle", contract, profile)
    assert result.exit_code == 0, result.stderr
    outcome = run(tmp_path / "bundle", state_dir=tmp_path / "state", profile=profile, verify=True)
    assert outcome.success, outcome.stdout + outcome.stderr
    (stream,) = (tmp_path / "state").glob("runs/*/emits/orders.ndjson")
    drawn = [json.loads(line) for line in stream.read_text(encoding="utf-8").splitlines()]
    return result, orders._block(tmp_path / "bundle")["emits"]["orders"]["fidelity"], drawn


def _scored(block: Dict[str, Any]) -> List[Tuple[str, Optional[str]]]:
    return [
        (item["property"], item.get("groupBy"))
        for item in block["properties"]
        if item["column"] == "items"
    ]


def _said(result: Any) -> str:
    return " ".join(result.stdout.split())


EDGES = ["0", "50", "100"]
BY_KIND = {"a": [800, 200], "b": [200, 800]}


def test_grouped_bins_are_cut_at_the_range_and_the_run_verifies(tmp_path: Path) -> None:
    result, block, drawn = _bundle(tmp_path, "between 0 and 60", EDGES, BY_KIND)
    items = block["columns"]["items"]
    assert items["bins"] == ["0", "50", "60"] and items["given"] == "kind"
    assert {
        name: [Fraction(text) for text in row] for name, row in items["binWeightsGiven"].items()
    } == {
        "a": [Fraction(4, 5), Fraction(1, 5)],
        "b": [Fraction(1, 5), Fraction(4, 5)],
    }
    assert max(row[1] for row in drawn) <= 60 and CUT in _said(result)
    # Each group keeps its published counts in both cells, so the histograms are still scored.
    assert ("marginalHistogram", None) in _scored(block)
    assert ("marginalHistogram", "kind") in _scored(block)


def test_a_range_that_leaves_one_bin_leaves_the_histograms_out(tmp_path: Path) -> None:
    result, block, drawn = _bundle(tmp_path, "between 0 and 49", EDGES, BY_KIND)
    items = block["columns"]["items"]
    assert items["bins"] == ["0", "49"]
    assert all(0 <= row[1] <= 49 for row in drawn)
    assert not [name for name, _ in _scored(block) if name == "marginalHistogram"]
    assert LEFT_OUT in _said(result)


def test_a_group_with_no_record_inside_draws_evenly_over_the_range(tmp_path: Path) -> None:
    edges = ["0", "10", "20", "100"]
    by_kind = {"a": [500, 500, 0], "b": [0, 0, 1000]}
    _, block, drawn = _bundle(tmp_path, "between 0 and 19", edges, by_kind)
    items = block["columns"]["items"]
    assert items["bins"] == ["0", "10", "19"]
    assert [Fraction(text) for text in items["binWeightsGiven"]["b"]] == [Fraction(1, 2)] * 2
    assert all(0 <= row[1] <= 19 for row in drawn)


def test_a_range_that_ends_on_an_edge_keeps_that_one_value(tmp_path: Path) -> None:
    edges = ["0", "10", "20", "100"]
    by_kind = {"a": [500, 300, 200], "b": [200, 300, 500]}
    _, block, drawn = _bundle(tmp_path, "between 0 and 20", edges, by_kind)
    items = block["columns"]["items"]
    assert items["bins"] == ["0", "10", "20"]
    assert [Fraction(text) for text in items["binWeightsGiven"]["a"]] == [
        Fraction(1, 2),
        Fraction(1, 2),
    ]
    assert max(row[1] for row in drawn) <= 20


def test_a_range_of_one_value_draws_it(tmp_path: Path) -> None:
    _, block, drawn = _bundle(tmp_path, "between 7 and 7", EDGES, BY_KIND)
    assert "given" not in block["columns"]["items"]
    assert {row[1] for row in drawn} == {7}


@pytest.mark.parametrize(
    ("constraint", "counts"),
    [
        ("between 0 and 10", [20, 1980]),
        ("between 0 and 9", [20, 1980]),
        ("between 5 and 10", [20, 1980]),
        ("between 10 and 100", [1980, 20]),
    ],
)
@pytest.mark.parametrize("rows", [ROWS, 40000])
def test_a_range_that_keeps_a_thin_cell_leaves_the_histogram_out(
    tmp_path: Path, constraint: str, counts: List[int], rows: int
) -> None:
    result, block, _ = _bundle(
        tmp_path, constraint, ["0", "10", "100"], None, [c * rows // ROWS for c in counts], rows
    )
    assert _scored(block) == []
    assert LEFT_OUT in _said(result)


@pytest.mark.parametrize("constraint", [None, "between 0 and 100", ">= 0", "between 5 and 100"])
def test_a_draw_inside_the_range_or_within_the_margin_keeps_its_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, constraint: Optional[str]
) -> None:
    """Both steps switched off write the same bundle, where the range takes little or nothing."""
    counts = {"a": [900, 100], "b": [100, 900]}
    grouped = counts if constraint != "between 5 and 100" else None
    for name in ("held", "before"):
        folder = tmp_path / name
        folder.mkdir()
        if name == "before":
            monkeypatch.setattr(author, "hold_given_bins", lambda *given: None)
            monkeypatch.setattr(author, "drop_missed_histograms", lambda *given: None)
        result, block, _ = _bundle(folder, constraint, EDGES, grouped, [1000, 1000])
        assert ("marginalHistogram", None) in _scored(block)
        assert LEFT_OUT not in _said(result) and CUT not in _said(result)
    files = [
        {
            path.name: path.read_bytes()
            for path in sorted((tmp_path / name / "bundle").iterdir())
            if path.is_file()
        }
        for name in ("held", "before")
    ]
    assert files[0] == files[1]


def test_a_weightless_bin_past_the_range_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No group counts a record past the range, so no row was drawn there and the bins stay."""
    edges = ["0", "50", "100", "200"]
    by_kind = {"a": [800, 200, 0], "b": [200, 800, 0]}
    result, block, _ = _bundle(tmp_path, "between 0 and 99", edges, by_kind)
    assert block["columns"]["items"]["bins"] == edges and CUT not in _said(result)


# ---------------------------------------------------------------------------
# What the two steps leave alone
# ---------------------------------------------------------------------------


def _drawn_given(given: Any, table: Any) -> Tuple[ColumnPlan, ColumnContext]:
    """A column drawn over 0 to 100 given *given*, whose contract holds it to 0 to 60."""
    context = ColumnContext(
        column=CompiledColumn(
            name="items",
            logical_type=parse_logical_type("int"),
            required=True,
            declared_type="int",
        ),
        expose_index=0,
        schema_index=0,
        product_ref="orders",
        profile_tokens=("tables", "orders", "columns", "items"),
        entry={},
        rows=ROWS,
        minimum_cell=1,
        range_rule=parse_range("between 0 and 60"),
    )
    plan = ColumnPlan("items")
    plan.declaration = {"bins": list(EDGES), "given": given, "binWeightsGiven": table}
    return plan, context


@pytest.mark.parametrize(
    ("given", "table", "cliques"),
    [
        (["kind", "tier"], {"a": {"gold": ["8", "2"]}, "b": {"gold": ["2", "8"]}}, set()),
        ("kind", {"a": ["8", "2"], "b": ["2", "8"]}, {"items"}),
    ],
)
def test_a_column_a_clique_draws_is_left_alone(given: Any, table: Any, cliques: Any) -> None:
    plan, context = _drawn_given(given, table)
    before = copy.deepcopy(plan.declaration)
    hold_given_bins([plan], {"items": context}, cliques)
    assert plan.declaration == before and not plan.assumptions


def test_a_histogram_per_entity_is_not_what_the_rows_are_scored_on() -> None:
    per_row = _histogram(EDGES, {"": [900, 100]})
    entry = {"statistics": [{**_histogram(EDGES, {"": [500, 500]}), "per": ["kind"]}, per_row]}
    prop = PropertyPlan(
        {"property": "marginalHistogram", "column": "items", "bins": EDGES}, [], True
    )
    assert _statistic_of(prop, entry) is per_row


@pytest.mark.parametrize(("nulls", "missed"), [("0", True), ("0.9", False)])
def test_the_margin_counts_the_rows_that_hold_a_value(nulls: str, missed: bool) -> None:
    """A run scores its filled rows alone, so a column mostly empty has the wider margin of few rows."""
    plan, context = _drawn_given("kind", {})
    edges = ["0", "10", "100"]
    context = replace(context, entry={"statistics": [_histogram(edges, {"": [600, 3400]})]})
    plan.declaration = {"bins": ["10", "100"], "binWeights": ["1"], "nullFraction": nulls}
    prop = PropertyPlan(
        {
            "property": "marginalHistogram",
            "column": "items",
            "bins": edges,
            "tolerance": {"max": "0.10"},
        },
        [],
        True,
    )
    bounds = (Fraction(10), Fraction(100))
    assert _is_missed(plan, prop, context, bounds, Fraction(1), 40000) is missed
