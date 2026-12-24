# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` declares the joined-row statistics it reads, so ``verify`` compares the run with them.

A profile of format 1-8-0 may publish statistics over a relationship's joined rows. init reads some into
a rule's settings (``test_init_relationship_settings.py``). Each one it reads is also an entry of the
child's ``fidelity.relationships``, unless ``verify`` would refuse it whatever the run holds: init then
leaves it out and its output says why.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

import pytest
import yaml

from flux_engine.author.joined_checks import plan_joined_checks
from flux_engine.author.relationship_settings import plan_relationship_settings
from flux_engine.seam.keys import compile_keys
from flux_engine.stages.apply import apply
from flux_engine.stages.verify import verify
from flux_stats.profile import parse_profile
from tests.author.test_init_relationship_settings import (
    DAY,
    NAMESPACE,
    PICKED_AFTER_SOWN,
    SAMPLE,
    SHARE,
    WEIGHTS,
    WITHIN_YIELD,
    _block,
    _contract,
    _histogram,
    _init,
    _initialised,
    _profile,
    _share,
    _statistic,
)

pytestmark = pytest.mark.integration

TOLERANCE = {"type": "distance", "measure": "totalVariation", "max": "0.10", "sampling": True}
DIFFERENCE = {"difference": {"column": "weight_kg", "parent": "yield_kg"}}
RULE_ID = "relationship:plot:rule:weight_within_yield"
EXPRESSION_ID = "relationship:plot:expression:0"


def _declared(tmp_path: Path) -> Optional[List[Dict[str, Any]]]:
    fidelity = _block(tmp_path)["emits"]["harvest"]["fidelity"]
    found: Optional[List[Dict[str, Any]]] = fidelity.get("relationships")
    return found


def _report(result: Any) -> Dict[str, Any]:
    (expose,) = [item for item in result.artifacts["exposes"] if item["exposeId"] == "harvest"]
    found: Dict[str, Any] = expose
    return found


def _left_out(result: Any) -> Dict[str, str]:
    """What the report says is not declared, by the statistic's name, and that the text says it too."""
    found = {
        item["statistic"]: item["reason"]
        for item in _report(result).get("relationshipsLeftOut", ())
    }
    for name, reason in found.items():
        assert name in result.stdout and reason in result.stdout
    return found


# -- what is declared ------------------------------------------------------------------------


def test_each_statistic_init_reads_is_declared_for_verify(tmp_path: Path) -> None:
    result = _init(tmp_path, _contract(WITHIN_YIELD), _profile(SHARE, WEIGHTS))
    assert result.exit_code == 0, result.stderr
    assert _declared(tmp_path) == [
        {
            "relationship": "plot",
            "rules": [{"rule": "weight_within_yield", "tolerance": TOLERANCE}],
            "expressions": [
                {
                    "expression": DIFFERENCE,
                    "bins": ["-20", "-5", "0", "10"],
                    "tolerance": TOLERANCE,
                }
            ],
        }
    ]
    assert [list(entry) for entry in _declared(tmp_path) or ()] == [
        ["relationship", "rules", "expressions"]
    ]
    assert _report(result)["relationships"] == _declared(tmp_path)
    assert _left_out(result) == {}
    # The table declares no property of a column, and it has something to verify all the same.
    assert _report(result)["properties"] == []
    (line,) = [each for each in result.stdout.splitlines() if "nothing to verify" in each]
    assert "plot" in line and "harvest" not in line


def test_the_numbers_of_a_declaration_have_their_source_in_the_register(tmp_path: Path) -> None:
    _initialised(tmp_path, _contract(WITHIN_YIELD), _profile(SHARE, WEIGHTS))
    below = f"/extensions/{NAMESPACE.replace('/', '~1')}/emits/harvest/fidelity/relationships/0/"
    found = {
        entry["pointer"][len(below) :]: entry
        for entry in _block(tmp_path)["parameters"]
        if entry["pointer"].startswith(below)
    }
    tolerances = {"rules/0/tolerance/max", "expressions/0/tolerance/max"}
    edges = {f"expressions/0/bins/{index}" for index in range(4)}
    assert set(found) == tolerances | edges
    assert {found[key]["source"] for key in tolerances} == {"assumption"}
    for key in edges:
        assert found[key]["source"] == "profile"
        assert found[key]["statistic"] == {
            "pointer": "/relationships/0/expressions/0/statistics/0",
            "definition": "marginalHistogram/1",
        }


@pytest.mark.parametrize("withheld", [False, True])
def test_a_profile_with_no_joined_row_statistic_to_read_declares_none(
    tmp_path: Path, withheld: bool
) -> None:
    share = _share(0, 0, withheld=True) if withheld else None
    result = _init(tmp_path, _contract(WITHIN_YIELD), _profile(share))
    assert result.exit_code == 0, result.stderr
    assert _declared(tmp_path) is None
    assert not {"relationships", "relationshipsLeftOut"} & set(_report(result))
    assert "joined-row" not in result.stdout


def test_a_statistic_init_does_not_read_is_not_declared(tmp_path: Path) -> None:
    # 20 percent violate, outside the band, so the run takes the band's middle and not the share.
    result = _init(tmp_path, _contract(WITHIN_YIELD), _profile(_share(240, 960)))
    assert result.exit_code == 0, result.stderr
    assert _declared(tmp_path) is None


# -- what is left out, and why ---------------------------------------------------------------


def test_a_difference_of_two_dates_is_left_out(tmp_path: Path) -> None:
    edges = [str(days * DAY) for days in (0, 7, 30, 90)]
    rule = PICKED_AFTER_SOWN.replace("mustBeLessOrEqualTo: 10", "mustBeLessOrEqualTo: 0")
    expression = _histogram("picked_on", "sown_on", edges, [500, 400, 300])
    result = _init(tmp_path, _contract(rule), _profile(None, expression))
    assert result.exit_code == 0, result.stderr
    assert _declared(tmp_path) is None
    ((name, reason),) = _left_out(result).items()
    assert name == "difference of picked_on and sown_on over relationship plot"
    assert "neither a number nor a timestamp" in reason and "FLX-5030" in reason


@pytest.mark.parametrize(
    ("share", "band", "when"),
    [
        (None, "mustBeLessOrEqualTo: 10", ""),
        (_share(240, 960), "mustBeLessOrEqualTo: 10", ""),
        (_share(50, 1150), "mustBeBetween: [10, 30]", ""),
        (_share(30, 570), "mustBeLessOrEqualTo: 10", '\n          when: "harvest_id > 600"'),
    ],
    ids=["no-share", "above-the-band", "below-the-band", "some-rows"],
)
def test_a_histogram_is_declared_whatever_share_of_the_rows_the_rule_draws(
    tmp_path: Path, share: Optional[Dict[str, Any]], band: str, when: str
) -> None:
    """How near a run comes to it is for ``verify`` to say."""
    rule = WITHIN_YIELD.replace("mustBeLessOrEqualTo: 10", band) + when
    result = _init(tmp_path, _contract(rule), _profile(share, WEIGHTS))
    assert result.exit_code == 0, result.stderr
    (entry,) = _declared(tmp_path) or [{}]
    assert "expressions" in entry and _left_out(result) == {}
    (line,) = [each for each in result.stdout.splitlines() if "for every parent alike" in each]
    assert (
        "a histogram of harvest (over relationship plot)" in line
        and "raise the entry's `max`" in line
    )


def test_a_profile_that_joins_on_other_columns_is_left_out(tmp_path: Path) -> None:
    profile = _profile(SHARE, WEIGHTS)
    for side, column in (("parent", "yield_kg"), ("child", "weight_kg")):
        profile["relationships"][0][side]["columns"] = [column]
    result = _init(tmp_path, _contract(WITHIN_YIELD), profile)
    assert result.exit_code == 0, result.stderr
    assert _declared(tmp_path) is None
    reasons = _left_out(result)
    assert len(reasons) == 2 and all("on other columns" in each for each in reasons.values())


def test_a_histogram_whose_bins_are_not_on_the_grid_is_left_out(tmp_path: Path) -> None:
    ratio = _histogram("weight_kg", "yield_kg", ["0.1", "0.9", "1", "1.1"], [700, 440, 60])
    ratio["expression"] = {"ratio": {"column": "weight_kg", "parent": "yield_kg"}}
    result = _init(tmp_path, _contract(WITHIN_YIELD), _profile(SHARE, ratio))
    assert result.exit_code == 0, result.stderr
    (entry,) = _declared(tmp_path) or [{}]
    assert "expressions" not in entry
    (reason,) = _left_out(result).values()
    assert "does not land on the grid" in reason and "FLX-5032" in reason
    assert "for every parent alike" not in result.stdout, "no histogram is declared that could fail"


# -- the planner: what verify refuses before it counts a row ---------------------------------


def _versioned() -> Dict[str, Any]:
    """The garden with plots that keep versions: a harvest names the plot, not one version of it."""
    contract: Dict[str, Any] = yaml.safe_load(_contract(WITHIN_YIELD))
    plot = contract["exposes"][0]
    plot["contract"]["schema"][:0] = [
        {"name": "plot_sk", "type": "INT", "required": True},
        {"name": "valid_from", "type": "DATE", "required": True},
        {"name": "valid_to", "type": "DATE", "required": False},
    ]
    window = [
        {"name": name, "expr": name, "type": "time", "typeParams": {"validityParams": {end: True}}}
        for name, end in (("valid_from", "isStart"), ("valid_to", "isEnd"))
    ]
    plot["semantics"] = {
        "entities": [
            {"name": "plot_version", "type": "primary", "expr": "plot_sk"},
            {"name": "plot", "type": "natural", "expr": "plot_id"},
        ],
        "dimensions": window,
    }
    return contract


def _checks(contract: Dict[str, Any], profile: Dict[str, Any]) -> Any:
    settings = plan_relationship_settings(
        contract, profile, compile_keys(contract), frozenset({"plot", "harvest"})
    )
    emits: Dict[str, Any] = {"harvest": {"fidelity": {**_FIDELITY}}}
    wrote = settings.merge_into(emits)
    return plan_joined_checks(contract, profile, parse_profile(profile), settings, wrote, emits)


_FIDELITY: Mapping[str, Any] = {
    "encoding": {"fractionalBits": 16, "rounding": "floor"},
    "records": {"min": 1, "max": 1_000_000},
    "columns": {"weight_kg": {"range": {"min": "0", "max": "1000"}}},
    "properties": [],
    "budget": {"maxChecksPerState": 20},
    "failureAction": "withholdBundle",
}


def test_a_parent_that_keeps_versions_under_the_key_is_left_out() -> None:
    checks = _checks(_versioned(), _profile(SHARE, WEIGHTS))
    assert checks.declared == {}
    reasons = [reason for _, reason in checks.left_out["harvest"]]
    assert len(reasons) == 2
    assert all("keeps versions of its rows under the key" in each for each in reasons)
    assert all("FLX-5005" in each for each in reasons)


def test_a_parent_joined_on_the_key_of_one_version_is_declared() -> None:
    contract = _versioned()
    link = contract["exposes"][1]["semantics"]["relationships"][0]
    link["toColumns"] = ["plot_sk"]
    profile = _profile(SHARE, WEIGHTS)
    profile["relationships"][0]["parent"]["columns"] = ["plot_sk"]
    profile["tables"]["plot"]["columns"]["plot_sk"] = {"domain": "number"}
    checks = _checks(contract, profile)
    assert checks.left_out == {} and list(checks.declared) == ["harvest"]


def test_a_copula_in_the_block_leaves_nothing_out() -> None:
    """``verify`` reads the block without its copula, which the generator alone reads."""
    contract, profile = yaml.safe_load(_contract(WITHIN_YIELD)), _profile(SHARE, WEIGHTS)
    settings = plan_relationship_settings(
        contract, profile, compile_keys(contract), frozenset({"plot", "harvest"})
    )
    fidelity = {**_FIDELITY, "copula": {"family": "gaussian"}}
    emits: Dict[str, Any] = {"harvest": {"fidelity": fidelity}}
    wrote = settings.merge_into(emits)
    checks = plan_joined_checks(contract, profile, parse_profile(profile), settings, wrote, emits)
    assert checks.left_out == {} and list(checks.declared) == ["harvest"]


def test_a_rule_that_reads_a_table_with_versions_is_left_out() -> None:
    """The share is over the plot, and the rule reads the plot's version through another link."""
    contract = _versioned()
    harvest, held = contract["exposes"][1], yaml.safe_load(_contract(WITHIN_YIELD))["exposes"][0]
    contract["exposes"].append({**held, "exposeId": "field"})
    links = harvest["semantics"]["relationships"]
    links.append({**links[0], "name": "field", "to": "field"})
    harvest["contract"]["invariants"] = [
        {
            "id": "weight_within_yield",
            "derive": "weight_kg",
            "expr": "plot.yield_kg",
            "mustBeLessOrEqualTo": 10,
            "unit": "percent",
        }
    ]
    profile = _profile(SHARE)
    profile["tables"]["field"] = profile["tables"]["plot"]
    (entry,) = profile["relationships"]
    entry["name"], entry["parent"]["table"] = "field", "field"
    settings = plan_relationship_settings(
        contract, profile, compile_keys(contract), frozenset({"plot", "field", "harvest"})
    )
    emits: Dict[str, Any] = {"harvest": {"fidelity": {**_FIDELITY}}}
    wrote = settings.merge_into(emits)
    checks = plan_joined_checks(contract, profile, parse_profile(profile), settings, wrote, emits)
    assert checks.declared == {}
    ((_, reason),) = checks.left_out["harvest"]
    assert "'plot' keeps versions of its rows under the key" in reason


def test_two_entries_of_the_profile_for_one_relationship_are_left_out() -> None:
    profile = _profile(SHARE, WEIGHTS)
    twin = copy.deepcopy(profile["relationships"][0])
    del twin["rules"], twin["expressions"]
    profile["relationships"].append(twin)
    checks = _checks(yaml.safe_load(_contract(WITHIN_YIELD)), profile)
    assert checks.declared == {}
    assert all("two entries" in reason for _, reason in checks.left_out["harvest"])


def test_an_operand_the_profile_reads_as_an_instant_is_left_out() -> None:
    profile = _profile(SHARE, WEIGHTS)
    profile["tables"]["plot"]["columns"]["yield_kg"]["domain"] = "timestamp"
    checks = _checks(yaml.safe_load(_contract(WITHIN_YIELD)), profile)
    assert "expressions" not in checks.declared["harvest"][0]
    ((_, reason),) = checks.left_out["harvest"]
    assert "'yield_kg' of 'plot' as timestamp" in reason and "FLX-5037" in reason


def test_a_rule_published_over_two_relationships_takes_its_target_from_the_first() -> None:
    contract = yaml.safe_load(_contract(WITHIN_YIELD))
    harvest = contract["exposes"][1]
    harvest["contract"]["schema"].append({"name": "second_id", "type": "INT", "required": True})
    links = harvest["semantics"]["relationships"]
    links.append({**links[0], "name": "second", "fromColumns": ["second_id"]})
    profile = _profile(SHARE, WEIGHTS)
    profile["tables"]["harvest"]["columns"]["second_id"] = {"domain": "number"}
    other = copy.deepcopy(profile["relationships"][0])
    other["name"], other["child"]["columns"] = "second", ["second_id"]
    other["rules"] = [_share(15, 1185)]
    del other["expressions"]
    profile["relationships"].append(other)
    settings = plan_relationship_settings(
        contract, profile, compile_keys(contract), frozenset({"plot", "harvest"})
    )
    assert settings.settings["harvest"]["weight_within_yield"]["target"] == "5"
    assert (
        "another statistic already sets the target"
        in dict(settings.unused)[("relationships", "1", "rules", "0", "statistics", "0")]
    )
    checks = _checks(contract, profile)
    assert [entry["relationship"] for entry in checks.declared["harvest"]] == ["plot"]


# -- the whole way ---------------------------------------------------------------------------


def _measured() -> Dict[str, Any]:
    """200 plots that yield 100 to 500 kg and 1200 harvests, 60 of them over what their plot yields."""

    def metric(definition: str, value: Any) -> Dict[str, Any]:
        return {
            "definition": definition,
            "status": "F",
            "sampleSize": SAMPLE,
            "disclosure": "acro-default",
            "value": value,
        }

    profile = _profile(
        _share(60, 1140),
        _histogram("weight_kg", "yield_kg", ["-60", "-20", "1", "15"], [500, 640, 60]),
    )
    profile["tables"]["plot"]["rowCount"] = 200
    profile["tables"]["plot"]["columns"]["yield_kg"]["metrics"] = {
        "count": metric("count/1", 200),
        "min": metric("min/1", "100"),
        "max": metric("max/1", "500"),
    }
    return profile


def _circle(
    tmp_path: Path,
    edit: Optional[Callable[[Dict[str, Any]], None]] = None,
    *,
    profile_document: Optional[Dict[str, Any]] = None,
    contract: Optional[str] = None,
) -> Any:
    """init, an optional *edit* of the bundle's FLUX block, then the run and its verify against the profile."""
    tmp_path.mkdir(exist_ok=True)
    _initialised(tmp_path, contract or _contract(WITHIN_YIELD), profile_document or _measured())
    simulation = tmp_path / "bundle" / "simulation.flux.yml"
    if edit is not None:
        document = yaml.safe_load(simulation.read_text("utf-8"))
        edit(document["extensions"][NAMESPACE])
        simulation.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    profile = tmp_path / "p.json"
    state = tmp_path / "state"
    applied = apply(tmp_path / "bundle", state_dir=state, profile=profile)
    assert applied.success, applied.stderr
    run_id = str(applied.artifacts["run_id"])
    return verify(tmp_path / "bundle", run_id=run_id, state_dir=state, profile=profile)


def test_a_run_of_the_bundle_init_writes_passes_verify(tmp_path: Path) -> None:
    verified = _circle(tmp_path)
    assert verified.exit_code == 0, verified.stderr
    leg = verified.artifacts["fidelity"]["harvest"]
    assert leg["status"] == "passed" and leg["outside"] == [] and leg["refusals"] == []
    notes = " ".join(leg["notes"])
    assert "could not fail" not in notes
    assert json.dumps(_declared(tmp_path)).count("tolerance") == 2


def test_a_run_drawn_at_another_share_and_shape_fails_verify(tmp_path: Path) -> None:
    def shift(block: Dict[str, Any]) -> None:
        held = block["emits"]["harvest"]["invariants"]["weight_within_yield"]
        # The rule's own band, 10 percent, still holds at 9.
        held["target"] = "9.9"
        held["distribution"]["binWeights"] = ["1000", "140", "60"]

    verified = _circle(tmp_path, shift)
    assert verified.exit_code == 1
    leg = verified.artifacts["fidelity"]["harvest"]
    assert leg["refusals"] == []
    assert EXPRESSION_ID in {entry["propertyId"] for entry in leg["outside"]}


def test_a_small_table_whose_own_histogram_is_published_goes_the_whole_way(tmp_path: Path) -> None:
    """The rule draws the column, so its rows are not allocated exactly, which a rule cannot read."""
    profile = _measured()
    own = _statistic([250, 300, 300, 350], False, False, bins=["40", "150", "250", "350", "515"])
    profile["tables"]["harvest"]["columns"]["weight_kg"]["statistics"] = [own]
    verified = _circle(tmp_path, profile_document=profile)
    columns = _block(tmp_path)["emits"]["harvest"]["fidelity"]["columns"]
    assert "binWeights" in columns["weight_kg"] and "allocation" not in columns["weight_kg"]
    leg = verified.artifacts["fidelity"]["harvest"]
    assert leg["refusals"] == []
    assert not {entry["propertyId"] for entry in leg["outside"]} & {RULE_ID, EXPRESSION_ID}
    assert verified.exit_code == 0, verified.stderr


def test_a_difference_that_depends_on_the_parent_fails_its_own_check_alone(tmp_path: Path) -> None:
    """In the source a harvest weighs a tenth of its plot's yield: the run keeps the rule, not the histogram."""
    rule = WITHIN_YIELD.replace("weight_kg >= 1", "weight_kg >= 0").replace(": 10", ": 0")
    weighed = _histogram(
        "weight_kg", "yield_kg", ["-500", "-300", "-150", "-50", "0"], [415, 410, 275, 105]
    )
    profile = _measured()
    metrics = profile["tables"]["plot"]["columns"]["yield_kg"]["metrics"]
    metrics["min"]["value"] = "10"
    profile["tables"]["harvest"]["columns"]["weight_kg"]["metrics"] = {
        "count": {**metrics["count"], "value": 1200},
        "min": {**metrics["min"], "value": "0"},
        "max": {**metrics["max"], "value": "500"},
    }
    del profile["relationships"][0]["rules"]
    profile["relationships"][0]["expressions"] = [weighed]

    verified = _circle(tmp_path / "declared", profile_document=profile, contract=_contract(rule))
    assert verified.exit_code == 1
    leg = verified.artifacts["fidelity"]["harvest"]
    assert [entry["propertyId"] for entry in leg["outside"]] == [EXPRESSION_ID]
    assert leg["refusals"] == []
    lines = {line["rule"]: line for line in verified.artifacts["rules"]["emits"]["harvest"]}
    assert (
        lines["weight_within_yield"]["satisfied"] == lines["weight_within_yield"]["total"] == 1200
    )

    def widen(block: Dict[str, Any]) -> None:
        (entry,) = block["emits"]["harvest"]["fidelity"]["relationships"]
        entry["expressions"][0]["tolerance"]["max"] = "1"

    def take_out(block: Dict[str, Any]) -> None:
        del block["emits"]["harvest"]["fidelity"]["relationships"]
        block["parameters"] = [
            line
            for line in block["parameters"]
            if "/fidelity/relationships/" not in line["pointer"]
        ]

    for name, way_out in (("widened", widen), ("without", take_out)):
        done = _circle(tmp_path / name, way_out, profile_document=profile, contract=_contract(rule))
        assert done.exit_code == 0, f"{name}: {done.stderr}"
