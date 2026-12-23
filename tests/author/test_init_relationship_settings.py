# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` writes a rule's FLUX settings from a profile's statistics over joined rows.

A profile of format 1-8-0 may publish, for a relationship, the share of its joined rows that
violate a contract rule and the histogram of a difference or a ratio of a child column and a
parent column, but only when the document names ``joinedRows`` in ``withoutNoise``. Under the
emit's ``invariants`` init writes the rule's ``target`` (inside its percent band) and, for the one
bounds-form check that bounds the expression's column by the parent's, ``generates`` and a
``distribution``. A statistic init cannot place stays unused, so ``--strict`` refuses it.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import pytest
import yaml

from flux_engine.author.bundle import AuthoredExpose, _tied_columns
from flux_engine.author.columns import ColumnPlan
from flux_engine.author.relationship_settings import Tie, plan_relationship_settings
from flux_engine.cli._init import run_init
from flux_engine.seam.keys import compile_keys
from flux_stats.errors import FluxError
from flux_stats.profile import parse_profile

pytestmark = pytest.mark.integration

NAMESPACE = "com.agentics.flux/1"
SCHEMA = "https://agenticstiger.github.io/flux/engine/spec/profile/1-8-0/FluxProfile.json"
SAMPLE = {"min": 1000, "max": 9999}
DAY = 86_400_000

#: A garden's plots, and the harvests weighed from each: a harvest never weighs more than its plot yields.
CONTRACT = """\
fluidVersion: "0.7.7"
kind: DataProduct
id: garden.harvests
name: Harvests
metadata:
  owner:
    team: garden-team
exposes:
  - exposeId: plot
    kind: table
    binding:
      platform: local
      format: parquet
      location: {{ path: ./out/plot.parquet }}
    contract:
      schema:
        - {{ name: plot_id, type: INT, required: true }}
        - {{ name: yield_kg, type: INT, required: true }}
        - {{ name: sown_on, type: DATE, required: true }}
    semantics:
      entities:
        - {{ name: plot, type: primary, expr: plot_id }}
  - exposeId: harvest
    kind: table
    binding:
      platform: local
      format: parquet
      location: {{ path: ./out/harvest.parquet }}
    contract:
      schema:
        - {{ name: harvest_id, type: INT, required: true }}
        - {{ name: plot_id, type: INT, required: true }}
        - {{ name: weight_kg, type: INT, required: true }}
        - {{ name: picked_on, type: DATE, required: true }}
      invariants:
{rules}
    semantics:
      entities:
        - {{ name: harvest, type: primary, expr: harvest_id }}
      relationships:
        - {{ name: plot, to: plot, fromColumns: [plot_id], toColumns: [plot_id], cardinality: many_to_one, joinType: inner }}
"""

WITHIN_YIELD = """\
        - id: weight_within_yield
          check: "weight_kg >= 1 AND weight_kg <= plot.yield_kg"
          mustBeLessOrEqualTo: 10
          unit: percent"""

PICKED_AFTER_SOWN = """\
        - id: picked_after_sown
          check: "picked_on >= plot.sown_on"
          mustBeLessOrEqualTo: 10
          unit: percent"""


def _contract(*rules: str) -> str:
    return CONTRACT.format(rules="\n".join(rules))


def _statistic(counts: List[int], levels: bool, withheld: bool, **extra: Any) -> Dict[str, Any]:
    group: Dict[str, Any] = {"group": "", "status": "C" if withheld else "F"}
    if not withheld:
        group["k"] = sum(counts)
        group["levelCounts" if levels else "binCounts"] = counts
    return {
        "definition": "levelHistogram/1" if levels else "marginalHistogram/1",
        **({"levels": ["false", "true"]} if levels else {}),
        **extra,
        "sampleSize": SAMPLE,
        "disclosure": "acro-default",
        "groups": [group],
    }


def _share(violating: int, holding: int, withheld: bool = False) -> Dict[str, Any]:
    return {
        "rule": "weight_within_yield",
        "statistics": [_statistic([violating, holding], True, withheld)],
    }


def _histogram(
    column: str, parent: str, bins: List[str], counts: List[int], withheld: bool = False
) -> Dict[str, Any]:
    return {
        "expression": {"difference": {"column": column, "parent": parent}},
        "statistics": [_statistic(counts, False, withheld, bins=bins)],
    }


def _profile(
    rule: Optional[Dict[str, Any]] = None,
    expression: Optional[Dict[str, Any]] = None,
    chosen: bool = True,
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "parent": {"table": "plot", "columns": ["plot_id"]},
        "child": {"table": "harvest", "columns": ["plot_id"]},
        "name": "plot",
        "statistics": [],
    }
    if rule is not None:
        entry["rules"] = [rule]
    if expression is not None:
        entry["expressions"] = [expression]
    document: Dict[str, Any] = {
        "_producer": "https://example.invalid/profiler",
        "_schemaURL": SCHEMA,
        "encoding": {"fractionalBits": 16, "rounding": "floor"},
        "disclosureRules": {
            "acro-default": {
                "minimumCell": 10,
                "zerosDisclosive": True,
                "roundingBase": 5,
                "dominance": {"n": 2, "k": "0.90"},
                "pRatio": "0.10",
            }
        },
        "tables": {
            "plot": {
                "columns": {
                    "plot_id": {"domain": "number"},
                    "yield_kg": {"domain": "number"},
                    "sown_on": {"domain": "timestamp"},
                }
            },
            "harvest": {
                "rowCount": 1200,
                "columns": {
                    "harvest_id": {"domain": "number"},
                    "plot_id": {"domain": "number"},
                    "weight_kg": {"domain": "number"},
                    "picked_on": {"domain": "timestamp"},
                },
            },
        },
        "relationships": [entry],
    }
    if chosen:
        document["withoutNoise"] = ["joinedRows"]
    return document


#: Of 1200 joined rows, 60 violate the rule (5 percent of them), and the differences fall in 3 bins.
SHARE = _share(60, 1140)
WEIGHTS = _histogram("weight_kg", "yield_kg", ["-20", "-5", "0", "10"], [300, 500, 400])


def _init(tmp_path: Path, contract: str, profile: Dict[str, Any], **flags: Any) -> Any:
    (tmp_path / "c.fluid.yaml").write_text(contract, encoding="utf-8")
    (tmp_path / "p.json").write_text(json.dumps(profile), encoding="utf-8")
    return run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "c.fluid.yaml"),
        profile=str(tmp_path / "p.json"),
        **flags,
    )


def _block(tmp_path: Path) -> Dict[str, Any]:
    text = (tmp_path / "bundle" / "simulation.flux.yml").read_text(encoding="utf-8")
    block: Dict[str, Any] = yaml.safe_load(text)["extensions"][NAMESPACE]
    return block


def _settings(tmp_path: Path) -> Mapping[str, Any]:
    emit: Mapping[str, Any] = _block(tmp_path)["emits"]["harvest"]
    return emit.get("invariants", {})


def _unused(tmp_path: Path) -> Dict[str, str]:
    return {item["statistic"]["pointer"]: item["reason"] for item in _block(tmp_path)["unused"]}


def _initialised(tmp_path: Path, contract: str, profile: Dict[str, Any]) -> None:
    result = _init(tmp_path, contract, profile)
    assert result.exit_code == 0, result.stderr


# -- what is written -------------------------------------------------------------------------


def test_a_share_and_a_histogram_set_the_target_and_the_draw(tmp_path: Path) -> None:
    _initialised(tmp_path, _contract(WITHIN_YIELD), _profile(SHARE, WEIGHTS))
    assert _settings(tmp_path) == {
        "weight_within_yield": {
            "target": "5",
            "generates": "weight_kg",
            "distribution": {
                "of": "weight_kg - plot.yield_kg",
                "bins": ["-20", "-5", "0", "10"],
                "binWeights": ["300", "500", "400"],
            },
        }
    }
    assert not [pointer for pointer in _unused(tmp_path) if "/rules/" in pointer]
    assert not [pointer for pointer in _unused(tmp_path) if "/expressions/" in pointer]


def test_the_percent_has_at_most_four_decimals(tmp_path: Path) -> None:
    _initialised(tmp_path, _contract(WITHIN_YIELD), _profile(_share(10, 2990), WEIGHTS))
    assert _settings(tmp_path)["weight_within_yield"]["target"] == "0.3333"


def test_a_check_that_generates_nothing_takes_no_target(tmp_path: Path) -> None:
    # No expression names the column, so no setting makes the check generate: a target would
    # set nothing, and the share stays unused with that reason.
    _initialised(tmp_path, _contract(WITHIN_YIELD), _profile(SHARE))
    assert "weight_within_yield" not in _settings(tmp_path)
    reasons = {p: r for p, r in _unused(tmp_path).items() if "/rules/" in p}
    assert "generates no column" in reasons["/relationships/0/rules/0/statistics/0"]


def test_a_share_outside_the_band_writes_no_target_and_stays_unused(tmp_path: Path) -> None:
    # 20 percent violate, and the band lets 10 percent: the engine takes the middle of the band.
    _initialised(tmp_path, _contract(WITHIN_YIELD), _profile(_share(240, 960), WEIGHTS))
    assert "target" not in _settings(tmp_path)["weight_within_yield"]
    reasons = {p: r for p, r in _unused(tmp_path).items() if "/rules/" in p}
    assert list(reasons) == ["/relationships/0/rules/0/statistics/0"]
    assert "strictly inside" in reasons["/relationships/0/rules/0/statistics/0"]


def test_a_share_of_a_rule_without_a_band_of_positive_width_writes_nothing(
    tmp_path: Path,
) -> None:
    exact = WITHIN_YIELD.replace("mustBeLessOrEqualTo: 10", "mustBeLessOrEqualTo: 0")
    _initialised(tmp_path, _contract(exact), _profile(SHARE))
    assert "weight_within_yield" not in _settings(tmp_path)
    assert "/relationships/0/rules/0/statistics/0" in _unused(tmp_path)


def test_a_difference_over_timestamps_is_left_unused_with_its_reason(tmp_path: Path) -> None:
    # The draw reads a difference of two numbers or of two dates; one over two timestamps is
    # no form it takes, so init leaves it unused rather than write a setting the plan refuses.
    contract = _contract(PICKED_AFTER_SOWN).replace("type: DATE", "type: TIMESTAMP")
    edges = [str(days * DAY) for days in (0, 7, 30, 90)]
    expression = _histogram("picked_on", "sown_on", edges, [500, 400, 300])
    _initialised(tmp_path, contract, _profile(None, expression))
    assert "picked_after_sown" not in _settings(tmp_path)
    reasons = {p: r for p, r in _unused(tmp_path).items() if "/expressions/" in p}
    assert "of two dates" in reasons["/relationships/0/expressions/0/statistics/0"]


def test_names_that_need_quoting_are_quoted_in_the_draw(tmp_path: Path) -> None:
    rule = WITHIN_YIELD.replace(
        'check: "weight_kg >= 1 AND weight_kg <= plot.yield_kg"',
        'check: \'"weight kg" >= 1 AND "weight kg" <= plot."yield kg"\'',
    )
    contract = (
        _contract(rule)
        .replace("name: weight_kg", "name: weight kg")
        .replace("name: yield_kg", "name: yield kg")
    )
    renamed = json.dumps(_profile(SHARE, WEIGHTS)).replace("weight_kg", "weight kg")
    profile = json.loads(renamed.replace("yield_kg", "yield kg"))
    _initialised(tmp_path, contract, profile)
    setting = _settings(tmp_path)["weight_within_yield"]
    assert setting["distribution"]["of"] == '"weight kg" - plot."yield kg"'
    assert setting["generates"] == "weight kg"


def test_a_difference_over_a_date_is_drawn_in_days(tmp_path: Path) -> None:
    edges = [str(days * DAY) for days in (0, 7, 30, 90)]
    expression = _histogram("picked_on", "sown_on", edges, [500, 400, 300])
    _initialised(tmp_path, _contract(PICKED_AFTER_SOWN), _profile(None, expression))
    assert _settings(tmp_path) == {
        "picked_after_sown": {
            "generates": "picked_on",
            "distribution": {
                "of": "DAYS_BETWEEN(plot.sown_on, picked_on)",
                "bins": ["0", "7", "30", "90"],
                "binWeights": ["500", "400", "300"],
            },
        }
    }


def test_a_withheld_table_writes_nothing_and_its_statistics_are_withheld(tmp_path: Path) -> None:
    rule = _share(0, 0, withheld=True)
    expression = _histogram("weight_kg", "yield_kg", ["-20", "-5", "0", "10"], [], withheld=True)
    result = _init(tmp_path, _contract(WITHIN_YIELD), _profile(rule, expression))
    assert result.exit_code == 0, result.stderr
    assert "invariants" not in _block(tmp_path)["emits"]["harvest"]
    assert not [pointer for pointer in _unused(tmp_path) if "/rules/" in pointer]


# -- what is not written ---------------------------------------------------------------------


def test_no_bounds_check_over_the_parent_writes_no_distribution_and_leaves_it_unused(
    tmp_path: Path,
) -> None:
    other = WITHIN_YIELD.replace("plot.yield_kg", "100")
    _initialised(tmp_path, _contract(other), _profile(None, WEIGHTS))
    assert "invariants" not in _block(tmp_path)["emits"]["harvest"]
    reasons = _unused(tmp_path)
    assert (
        "no check of the child expose is of bounds form"
        in reasons["/relationships/0/expressions/0/statistics/0"]
    )


def test_two_bounds_checks_over_the_parent_are_ambiguous(tmp_path: Path) -> None:
    twin = WITHIN_YIELD.replace("weight_within_yield", "weight_fits_yield")
    _initialised(tmp_path, _contract(WITHIN_YIELD, twin), _profile(None, WEIGHTS))
    assert "invariants" not in _block(tmp_path)["emits"]["harvest"]
    assert (
        "exactly one is needed" in _unused(tmp_path)["/relationships/0/expressions/0/statistics/0"]
    )


def test_strict_refuses_the_statistic_init_could_not_place(tmp_path: Path) -> None:
    other = WITHIN_YIELD.replace("plot.yield_kg", "100")
    result = _init(tmp_path, _contract(other), _profile(None, WEIGHTS), strict=True)
    assert result.exit_code != 0
    assert "/relationships/0/expressions/0/statistics/0" in result.stderr
    assert not (tmp_path / "bundle").exists()


def test_a_profile_without_the_choice_is_refused_by_the_reader() -> None:
    with pytest.raises(FluxError) as caught:
        parse_profile(_profile(SHARE, WEIGHTS, chosen=False))
    assert caught.value.code.code == "FLX-5036"


@pytest.mark.parametrize(
    ("other", "said"),
    [
        ("grade", "column 'weight_kg' is drawn given 'grade'"),
        ("zone", "column 'weight_kg' is what column 'zone' is drawn given"),
    ],
)
def test_a_column_tied_to_another_by_given_keeps_that_tie_and_takes_no_draw(
    tmp_path: Path, other: str, said: str
) -> None:
    """A rule draws no such column, so init leaves the joined-row histogram and says why."""
    contract = _contract(WITHIN_YIELD).replace(
        "        - { name: weight_kg, type: INT, required: true }\n",
        "        - { name: weight_kg, type: INT, required: true }\n"
        f"        - {{ name: {other}, type: STRING, required: true }}\n",
    )
    profile = _profile(None, WEIGHTS)
    columns = profile["tables"]["harvest"]["columns"]
    columns["weight_kg"] = {
        "domain": "category",
        "statistics": [_levels(["100", "200"], {"": [600, 600]})],
    }
    columns[other] = {
        "domain": "category",
        "statistics": [
            _levels(["a", "b"], {"": [600, 600]}),
            _levels(["a", "b"], {"100": [400, 200], "200": [200, 400]}, groupBy="weight_kg"),
        ],
    }
    _initialised(tmp_path, contract, profile)
    declared = _block(tmp_path)["emits"]["harvest"]["fidelity"]["columns"]
    assert "given" in declared["weight_kg"] or "given" in declared[other]
    assert _settings(tmp_path) == {}
    assert said in _unused(tmp_path)["/relationships/0/expressions/0/statistics/0"]


def test_what_a_given_ties_and_how() -> None:
    def column(name: str, given: Any = None) -> ColumnPlan:
        return ColumnPlan(name, {} if given is None else {"given": given})

    columns = [column("a"), column("b", "a"), column("c", ["a", "d"]), column("d")]
    columns += [column("e", "plot.kind"), column("f"), column("g", "plot.kind"), column("h", "g")]
    exposes = [
        AuthoredExpose("plot", columns=[column("kind"), column("plot_id")]),
        AuthoredExpose("harvest", columns=columns),
    ]
    held = {
        "a": Tie("is what column 'b' is drawn given", False),
        "b": Tie("is drawn given 'a'", False),
        "c": Tie("is drawn given 'a'", False),
        "d": Tie("is what column 'c' is drawn given", False),
        "e": Tie("is drawn given 'plot.kind'", True),
        # Drawn given a linked row and read by another column: the tie of its own table holds.
        "g": Tie("is what column 'h' is drawn given", False),
        "h": Tie("is drawn given 'g'", False),
    }
    read = {"kind": Tie("is what column 'e' of 'harvest' is drawn given", False)}
    keys = compile_keys(yaml.safe_load(_contract(WITHIN_YIELD)))
    assert _tied_columns(exposes, keys) == {"plot": read, "harvest": held}
    counts = [{"emit": "harvest", "relationship": "plot", "given": "plot_id"}]
    counted = Tie("is what the number of 'harvest' rows of each row is drawn given", False)
    assert _tied_columns(exposes, keys, counts) == {
        "plot": {**read, "plot_id": counted},
        "harvest": held,
    }
    assert (
        _tied_columns(exposes, keys, [{"emit": "harvest", "relationship": "plot"}])["plot"] == read
    )
    # The order of the columns and of the exposes changes no tie, only the column a reason names.
    turned = [AuthoredExpose(each.expose_id, columns=each.columns[::-1]) for each in exposes[::-1]]
    kinds = {
        expose_id: {name: tie.linked for name, tie in ties.items()}
        for expose_id, ties in _tied_columns(turned, keys).items()
    }
    assert kinds == {"plot": {"kind": False}, "harvest": {k: t.linked for k, t in held.items()}}


def test_a_column_of_the_tables_copula_stays_in_it_and_takes_no_draw(tmp_path: Path) -> None:
    contract = _contract(WITHIN_YIELD).replace(
        "        - { name: weight_kg, type: INT, required: true }\n",
        "        - { name: weight_kg, type: INT, required: true }\n"
        "        - { name: sugar, type: INT, required: true }\n",
    )
    profile = _profile(None, WEIGHTS)
    harvest = profile["tables"]["harvest"]
    harvest["rowCount"] = 200_000
    for name in ("weight_kg", "sugar"):
        bins = ["0", "125", "250", "375", "515"]
        statistic = _statistic([50_000] * 4, False, False, bins=bins)
        harvest["columns"][name] = {"domain": "number", "statistics": [statistic]}
    group = {"group": "", "k": 200_000, "status": "F", "S": "5000000000"}
    tau = {
        "definition": "kendallTau/1",
        "sampleSize": SAMPLE,
        "disclosure": "acro-default",
        "groups": [group],
    }
    harvest["columnPairs"] = [{"columns": ["weight_kg", "sugar"], "statistics": [tau]}]
    _initialised(tmp_path, contract, profile)
    fidelity = _block(tmp_path)["emits"]["harvest"]["fidelity"]
    assert "copula" in fidelity and "relationships" not in fidelity
    assert _settings(tmp_path) == {}
    reason = _unused(tmp_path)["/relationships/0/expressions/0/statistics/0"]
    assert "drawn with others by the table's copula" in reason


@pytest.mark.parametrize("band", [0, 10])
def test_a_column_given_a_linked_one_is_drawn_by_a_rule_without_violations(band: int) -> None:
    """The engine draws it under the rule, and has no draw for the rows that would violate it."""
    contract = yaml.safe_load(
        _contract(WITHIN_YIELD.replace("mustBeLessOrEqualTo: 10", f"mustBeLessOrEqualTo: {band}"))
    )
    plan = plan_relationship_settings(
        contract,
        _profile(None, WEIGHTS),
        compile_keys(contract),
        frozenset({"plot", "harvest"}),
        tied={"harvest": {"weight_kg": Tie("is drawn given 'plot.kind'", True)}},
    )
    assert ("harvest" in plan.settings) == (band == 0)
    reasons = [reason for _, reason in plan.unused]
    assert reasons == [] if band == 0 else "whose band allows violations" in reasons[0]


def _levels(levels: List[str], groups: Mapping[str, List[int]], **extra: Any) -> Dict[str, Any]:
    held = _statistic([1], True, False, **extra)
    held["levels"] = levels
    held["groups"] = [
        {"group": group, "status": "F", "k": sum(counts), "levelCounts": counts}
        for group, counts in groups.items()
    ]
    return held


# -- the planner -----------------------------------------------------------------------------


def _plan(profile: Dict[str, Any], held: Optional[Mapping[str, Any]] = None) -> Any:
    contract = yaml.safe_load(_contract(WITHIN_YIELD))
    return plan_relationship_settings(
        contract,
        profile,
        compile_keys(contract),
        frozenset({"plot", "harvest"}),
        held,
    )


def test_a_setting_the_bundle_already_holds_is_kept() -> None:
    held = {"harvest": {"weight_within_yield": {"target": "7", "generates": "weight_kg"}}}
    plan = _plan(_profile(SHARE, WEIGHTS), held)
    assert plan.settings == {}
    assert sorted(pointer for pointer, _ in plan.unused) == [
        ("relationships", "0", "expressions", "0", "statistics", "0"),
        ("relationships", "0", "rules", "0", "statistics", "0"),
    ]
    emits = {"harvest": {"invariants": copy.deepcopy(held)}}
    plan.merge_into(emits)
    assert emits["harvest"]["invariants"] == held


def test_merging_adds_only_the_settings_missing() -> None:
    plan = _plan(_profile(SHARE, WEIGHTS))
    emits: Dict[str, Any] = {"harvest": {"invariants": {"weight_within_yield": {"target": "7"}}}}
    plan.merge_into(emits)
    assert emits["harvest"]["invariants"]["weight_within_yield"]["target"] == "7"
    assert emits["harvest"]["invariants"]["weight_within_yield"]["generates"] == "weight_kg"


def test_nothing_is_planned_unless_the_document_names_the_choice() -> None:
    plan = _plan(_profile(SHARE, WEIGHTS, chosen=False))
    assert plan.settings == {} and plan.used == [] and plan.unused == []
