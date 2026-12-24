# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` writes a bundle for a contract ``derive`` whose band lets some rows violate it.

A run meets a ``percent`` band of positive width at a target inside it, and draws the rows that violate
the rule from the column's own bins or levels (EXPR-SPEC-2 section 7). init takes the draw off a column
that a rule sets, so it used to refuse its own bundle (``FLX-6205``) wherever it could not work out the
rule's bounds and the column lists no levels: a number that copies a parent's column, or a text the profile
says nothing of. It keeps the draw now, for those rows alone.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
import yaml

from flux_engine.stages.apply import apply
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.verify import verify
from tests.author.test_init_relationship_settings import (
    SAMPLE,
    SHARE,
    WITHIN_YIELD,
    _block,
    _contract,
    _init,
    _profile,
    _statistic,
)

pytestmark = pytest.mark.integration

RULE = "weight_within_yield"
PLOT_COLUMN = "        - { name: sown_on, type: DATE, required: true }\n"


def _copying(parent: str, declared: str, band: int = 10, expr: Optional[str] = None) -> str:
    """The garden, where a harvest's ``weight_kg`` copies its plot's *parent* column, of type *declared*."""
    rule = WITHIN_YIELD.replace(
        'check: "weight_kg >= 1 AND weight_kg <= plot.yield_kg"',
        f"derive: weight_kg\n          expr: {expr or f'plot.{parent}'}",
    ).replace("mustBeLessOrEqualTo: 10", f"mustBeLessOrEqualTo: {band}")
    contract = _contract(rule).replace(
        "name: weight_kg, type: INT", f"name: weight_kg, type: {declared}"
    )
    if parent == "soil":
        contract = contract.replace(
            PLOT_COLUMN, PLOT_COLUMN + "        - { name: soil, type: STRING, required: true }\n"
        )
    return contract


def _published(statistic: Optional[Dict[str, Any]], domain: str, text: bool) -> Dict[str, Any]:
    profile = _profile()
    held: Dict[str, Any] = {"domain": domain}
    if statistic is not None:
        held["statistics"] = [statistic]
    profile["tables"]["harvest"]["columns"]["weight_kg"] = held
    if text:
        profile["tables"]["plot"]["columns"]["soil"] = {"domain": "category"}
    return profile


def _levels(levels: List[str], counts: List[int]) -> Dict[str, Any]:
    return {**_statistic(counts, True, False), "levels": levels}


def _support(levels: List[str]) -> Dict[str, Any]:
    group = {"group": "", "status": "F", "k": 1200, "support": levels}
    held = {"sampleSize": SAMPLE, "disclosure": "acro-default", "groups": [group]}
    return {"definition": "support/1", **held}


def _run(tmp_path: Path) -> Any:
    profile, state = tmp_path / "p.json", tmp_path / "state"
    applied = apply(tmp_path / "bundle", state_dir=state, profile=profile)
    assert applied.success, applied.stderr
    run_id = str(applied.artifacts["run_id"])
    layout = RunLayout.for_state_dir(state, run_id)
    return layout, verify(tmp_path / "bundle", run_id=run_id, state_dir=state, profile=profile)


def _rows(layout: RunLayout, emit: str) -> List[Dict[str, Any]]:
    names = json.loads(layout.seam_attestation_path(emit).read_text("utf-8"))["columns"]
    lines = layout.emit_path(emit).read_text("utf-8").splitlines()
    return [dict(zip(names, json.loads(line), strict=True)) for line in lines]


HISTOGRAM = _statistic([600, 600], False, False, bins=["1000", "2000", "3000"])
SOILS = _levels(["clay", "loam"], [900, 300])


@pytest.mark.parametrize(
    ("parent", "declared", "domain", "statistic", "allowed"),
    [
        ("yield_kg", "INT", "number", HISTOGRAM, lambda value: 1000 <= value <= 3000),
        (
            "yield_kg",
            '"DECIMAL(9,2)"',
            "number",
            HISTOGRAM,
            lambda value: 1000 <= float(value) <= 3000,
        ),
        ("soil", "STRING", "category", None, lambda value: True),
    ],
    ids=["int", "decimal", "text-with-nothing-published"],
)
def test_the_rows_that_violate_the_rule_are_drawn_from_the_columns_own_statistics(
    tmp_path: Path, parent: str, declared: str, domain: str, statistic: Any, allowed: Any
) -> None:
    profile = _published(statistic, domain, text=parent == "soil")
    result = _init(tmp_path, _copying(parent, declared), profile)
    assert result.exit_code == 0, result.stderr
    fidelity = _block(tmp_path)["emits"]["harvest"]["fidelity"]
    kept = fidelity["columns"]["weight_kg"]
    assert "range" not in kept and ("levels" in kept or "bins" in kept)
    assert not [p for p in fidelity["properties"] if "weight_kg" in json.dumps(p)]
    (how,) = [line for line in result.stdout.splitlines() if line.startswith("  weight_kg ")]
    assert "set by a rule of the contract; the rows that violate it: " in how
    assert "its band lets some rows violate it" in result.stdout

    layout, verified = _run(tmp_path)
    given = {row["plot_id"]: row[parent] for row in _rows(layout, "plot")}
    rows = _rows(layout, "harvest")
    broken = [
        row["weight_kg"]
        for row in rows
        if row["weight_kg"] != given[row["plot_id"]]
        and str(row["weight_kg"]).rstrip("0").rstrip(".") != str(given[row["plot_id"]])
    ]
    assert broken and all(allowed(value) for value in broken)
    (line,) = [
        item for item in verified.artifacts["rules"]["emits"]["harvest"] if item["rule"] == RULE
    ]
    assert (line["satisfied"], line["total"]) == (len(rows) - len(broken), len(rows))
    assert line["met"] and verified.exit_code == 0, verified.stderr


@pytest.mark.parametrize(
    ("declared", "statistic"),
    [
        ("STRING", SOILS),
        ("STRING", _support(["clay", "loam"])),
        ("\"enum('clay', 'loam')\"", None),
    ],
    ids=["published-counts", "published-list", "enum"],
)
def test_a_column_that_lists_its_levels_draws_the_violating_rows_from_the_list(
    tmp_path: Path, declared: str, statistic: Any
) -> None:
    """The list stays declared under a rule, so init keeps nothing more and writes what it always wrote."""
    profile = _published(statistic, "category", text=True)
    if statistic is None:
        contract = _copying("soil", declared).replace(
            "name: soil, type: STRING", f"name: soil, type: {declared}"
        )
    else:
        contract = _copying("soil", declared)
    result = _init(tmp_path, contract, profile)
    assert result.exit_code == 0, result.stderr
    kept = _block(tmp_path)["emits"]["harvest"]["fidelity"]["columns"]["weight_kg"]
    assert set(kept) == {"support", "maxCardinality"}
    assert "the rows that violate it" not in result.stdout
    layout, verified = _run(tmp_path)
    assert {row["weight_kg"] for row in _rows(layout, "harvest")} >= {"clay", "loam"}
    (line,) = [
        item for item in verified.artifacts["rules"]["emits"]["harvest"] if item["rule"] == RULE
    ]
    assert line["satisfied"] < line["total"] and line["met"]
    assert verified.exit_code == 0, verified.stderr


def test_a_date_keeps_nothing_and_its_violating_rows_are_drawn_over_the_window(
    tmp_path: Path,
) -> None:
    profile = _published(None, "timestamp", text=False)
    result = _init(tmp_path, _copying("sown_on", "DATE"), profile)
    assert result.exit_code == 0, result.stderr
    assert "weight_kg" not in _block(tmp_path)["emits"]["harvest"]["fidelity"]["columns"]
    _, verified = _run(tmp_path)
    (line,) = [
        item for item in verified.artifacts["rules"]["emits"]["harvest"] if item["rule"] == RULE
    ]
    assert line["satisfied"] < line["total"] and line["met"]


def test_a_published_mean_is_no_check_of_a_column_its_rule_sets(tmp_path: Path) -> None:
    """A table with nothing else to verify takes no check over the bins kept for the violating rows."""
    profile = _published(HISTOGRAM, "number", text=False)
    mean = _statistic([1200], True, False)
    mean = {key: mean[key] for key in ("sampleSize", "disclosure")}
    group = {"group": "", "status": "F", "k": 1200, "Sx": str(2_400_000 * 2**16)}
    profile["tables"]["harvest"]["columns"]["weight_kg"]["statistics"].append(
        {**mean, "definition": "mean/1", "groups": [group]}
    )
    result = _init(tmp_path, _copying("yield_kg", "INT"), profile)
    assert result.exit_code == 0, result.stderr
    fidelity = _block(tmp_path)["emits"]["harvest"]["fidelity"]
    assert fidelity["properties"] == [] and "range" not in fidelity["columns"]["weight_kg"]
    _, verified = _run(tmp_path)
    assert verified.exit_code == 0, verified.stderr


def test_the_share_a_profile_publishes_is_the_target(tmp_path: Path) -> None:
    profile = _published(HISTOGRAM, "number", text=False)
    profile["relationships"] = _profile(SHARE)["relationships"]
    result = _init(tmp_path, _copying("yield_kg", "INT"), profile)
    assert result.exit_code == 0, result.stderr
    assert _block(tmp_path)["emits"]["harvest"]["invariants"] == {RULE: {"target": "5"}}


def test_a_rule_no_row_may_violate_keeps_no_draw(tmp_path: Path) -> None:
    profile = _published(HISTOGRAM, "number", text=False)
    result = _init(tmp_path, _copying("yield_kg", "INT", band=0), profile)
    assert result.exit_code == 0, result.stderr
    declared = _block(tmp_path)["emits"]["harvest"]["fidelity"]["columns"]
    assert not {"bins", "levels", "range"} & set(declared.get("weight_kg", {}))
    assert "the rows that violate it" not in result.stdout


def test_a_rule_whose_bounds_are_known_gives_the_column_its_range(tmp_path: Path) -> None:
    """A range is a draw too, so such a column needs nothing kept."""
    result = _init(
        tmp_path,
        _copying("yield_kg", "INT", expr="harvest_id + 1"),
        _published(None, "number", text=False),
    )
    assert result.exit_code == 0, result.stderr
    kept = _block(tmp_path)["emits"]["harvest"]["fidelity"]["columns"]["weight_kg"]
    assert "range" in kept and "bins" not in kept


def _unique() -> Dict[str, Any]:
    """A profile in which every value of ``weight_kg`` is its own, so init has no level to draw from."""
    profile = _published(None, "category", text=True)
    metric = {"status": "F", "sampleSize": SAMPLE, "disclosure": "acro-default", "value": 1200}
    profile["tables"]["harvest"]["columns"]["weight_kg"]["metrics"] = {
        "count": {**metric, "definition": "count/1"},
        "distinctCount": {**metric, "definition": "distinctCount/1"},
    }
    return profile


def test_a_column_with_nothing_to_draw_from_is_named_with_what_the_profile_lacks(
    tmp_path: Path,
) -> None:
    result = _init(tmp_path, _copying("soil", "STRING"), _unique())
    assert result.exit_code != 0
    assert "harvest: a rule of the contract sets column weight_kg" in result.stderr
    assert "publishes no histogram and no levels" in result.stderr
    assert "FLX-6205" not in result.stderr
    assert not (tmp_path / "bundle").exists()


def test_every_column_with_nothing_to_draw_from_is_named_at_once(tmp_path: Path) -> None:
    contract = yaml.safe_load(_copying("soil", "STRING"))
    held = contract["exposes"][1]["contract"]
    held["schema"].append({"name": "tag", "type": "STRING", "required": True})
    held["invariants"].append({**held["invariants"][0], "id": "tag_of_soil", "derive": "tag"})
    profile = _unique()
    columns = profile["tables"]["harvest"]["columns"]
    columns["tag"] = columns["weight_kg"]
    result = _init(tmp_path, yaml.safe_dump(contract, sort_keys=False), profile)
    assert result.exit_code != 0
    assert "sets column weight_kg" in result.stderr and "sets column tag" in result.stderr


def test_a_table_left_out_for_declaring_no_column_needs_nothing_to_draw_from(
    tmp_path: Path,
) -> None:
    """The rule's column is all the table could declare, so the bundle is written without the table."""
    contract = yaml.safe_load(_copying("soil", "STRING", expr="'x'"))
    harvest = contract["exposes"][1]
    harvest["contract"]["schema"] = [
        column
        for column in harvest["contract"]["schema"]
        if column["name"] in ("weight_kg", "picked_on")
    ]
    harvest["semantics"] = {}
    unique = _unique()
    for name in ("harvest_id", "plot_id"):
        del unique["tables"]["harvest"]["columns"][name]
    del unique["relationships"]
    result = _init(tmp_path, yaml.safe_dump(contract, sort_keys=False), unique)
    assert result.exit_code == 0, result.stderr
    assert "harvest: not written" in result.stdout
