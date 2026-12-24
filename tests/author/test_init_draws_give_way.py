# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A draw from a joined-row statistic gives way when the plan refuses the bundle that has it.

``fluxsim init`` turns the histogram of a column less, or over, a parent column into a rule that draws
the column. The engine refuses that where something else sets the column, or reads it before the
parent. init then writes the bundle without that draw, and the ledger lists the histogram as unused
with the plan's own reason: before a projection or a history gives way, and with a history file or a
given window as well. A bundle that is refused without the draws too is refused for that reason, and
one the plan accepts is planned once.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

import pytest
import yaml

from flux_engine.author import bundle as authoring
from flux_engine.cli._init import run_init
from flux_engine.stages.apply import apply
from flux_engine.stages.plan import plan
from flux_engine.stages.verify import verify

from . import test_association_init as clubs
from . import test_history_date_pairs as passes
from . import test_history_given_by_version as moods
from . import test_init_keeps_other_histories as others
from .test_asof_init import contract_with_invoice, profile_with_invoice
from .test_init_history_file import HISTORY_FILE
from .test_init_recount_after_declined_rates import LINE, _gym, _with_columns
from .test_init_relationship_settings import (
    DAY,
    NAMESPACE,
    SAMPLE,
    SCHEMA,
    WEIGHTS,
    _contract,
    _histogram,
    _profile,
    _statistic,
)
from .test_projection_init import CONTRACT as PLANS
from .test_projection_init import _profile_with

pytestmark = pytest.mark.integration

EXPRESSION = "expressions/0/statistics/0"


def _check(check: str, name: str = "bound") -> str:
    return (
        f"        - id: {name}\n"
        f'          check: "{check}"\n'
        "          mustBeLessOrEqualTo: 0\n"
        "          unit: percent"
    )


def _days(column: str, parent: str, name: str, child: str, table: str, key: str) -> Dict[str, Any]:
    """The relationship *name* with the days between two dates of its joined rows."""
    expression = _histogram(column, parent, ["0", str(30 * DAY), str(90 * DAY)], [600, 400])
    return {
        "name": name,
        "parent": {"table": table, "columns": [key]},
        "child": {"table": child, "columns": [key]},
        "statistics": [],
        "expressions": [expression],
    }


def _joined(profile: Dict[str, Any], entry: Dict[str, Any]) -> Dict[str, Any]:
    found = copy.deepcopy(profile)
    found["_schemaURL"], found["withoutNoise"] = SCHEMA, ["joinedRows"]
    found["disclosureRules"].setdefault(
        "acro-default", _profile()["disclosureRules"]["acro-default"]
    )
    found.setdefault("relationships", []).append(entry)
    return found


def _init(tmp_path: Path, contract: Any, profile: Mapping[str, Any], **options: Any) -> Any:
    text = contract if isinstance(contract, str) else yaml.safe_dump(contract, sort_keys=False)
    (tmp_path / "c.fluid.yml").write_text(text, encoding="utf-8")
    (tmp_path / "p.json").write_text(json.dumps(profile), encoding="utf-8")
    return run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "c.fluid.yml"),
        profile=str(tmp_path / "p.json"),
        **options,
    )


def _namespace(tmp_path: Path) -> Dict[str, Any]:
    text = (tmp_path / "bundle" / "simulation.flux.yml").read_text(encoding="utf-8")
    found: Dict[str, Any] = yaml.safe_load(text)["extensions"][NAMESPACE]
    return found


def _drawn(tmp_path: Path) -> List[Tuple[str, str]]:
    """The columns a rule draws, by emit."""
    return [
        (emit, setting["generates"])
        for emit, block in _namespace(tmp_path)["emits"].items()
        for setting in block.get("invariants", {}).values()
        if "generates" in setting
    ]


def _unused(result: Any, ending: str = EXPRESSION) -> str:
    """Why the one statistic whose pointer ends so is unused."""
    (state,) = [
        each
        for each in result.artifacts["ledger"]["statistics"]
        if each["pointer"].endswith(ending) and "/relationships/" in each["pointer"]
    ]
    assert state["state"] == "unused", state
    return str(state["note"])


def _runs(tmp_path: Path) -> Any:
    applied = apply(tmp_path / "bundle", state_dir=tmp_path / "state", profile=tmp_path / "p.json")
    assert applied.success, applied.stderr
    return applied


def _holds(tmp_path: Path) -> None:
    """``fluxsim verify`` passes the run: its rows hold the contract's rules."""
    checked = verify(
        tmp_path / "bundle",
        run_id=str(_runs(tmp_path).artifacts["run_id"]),
        state_dir=tmp_path / "state",
        profile=tmp_path / "p.json",
    )
    assert checked.exit_code == 0, checked.stderr


# -- the garden: one draw, and two ----------------------------------------------------------------


def _with_nulls() -> Tuple[str, Dict[str, Any]]:
    """A tenth of the weights is NULL, and the rule allows no violation, which a NULL is."""

    def metric(name: str, value: int) -> Dict[str, Any]:
        held = {"status": "F", "sampleSize": SAMPLE, "disclosure": "acro-default", "value": value}
        return {"definition": f"{name}/1", **held}

    contract = _contract(_check("weight_kg <= plot.yield_kg")).replace(
        "name: weight_kg, type: INT, required: true", "name: weight_kg, type: INT, required: false"
    )
    profile = _profile(None, WEIGHTS)
    profile["tables"]["harvest"]["columns"]["weight_kg"]["metrics"] = {
        "count": metric("count", 1080),
        "nullCount": metric("nullCount", 120),
    }
    return contract, profile


def test_a_draw_the_columns_nulls_forbid_is_left_out_with_the_plans_reason(tmp_path: Path) -> None:
    result = _init(tmp_path, *_with_nulls())
    assert result.exit_code == 0, result.stderr
    assert _drawn(tmp_path) == []
    why = _unused(result)
    assert "the plan refuses a bundle in which a rule draws column 'weight_kg'" in why
    assert "FLX-6204" in why and "the column's own NULLs come first" in why
    assert "relationships" not in _namespace(tmp_path)["emits"]["harvest"]["fidelity"]
    _runs(tmp_path)


def test_a_date_the_date_statistics_set_is_not_drawn_too(tmp_path: Path) -> None:
    """The relationship publishes the days as an order of two dates and as a joined-row histogram."""
    profile = _profile(None, _histogram("picked_on", "sown_on", ["0", str(90 * DAY)], [1200]))
    profile["disclosureRules"]["none"] = {}
    order = {**_statistic([900, 0, 300], True, False), "levels": ["after", "before", "same"]}
    gap = _statistic([600, 600], False, False, bins=["0", "30", "90"])
    order["disclosure"] = gap["disclosure"] = "none"
    profile["relationships"][0]["dates"] = [
        {"parent": "sown_on", "child": "picked_on", "statistics": [gap], "order": order}
    ]
    result = _init(tmp_path, _contract(_check("picked_on >= plot.sown_on")), profile)
    assert result.exit_code == 0, result.stderr
    assert _drawn(tmp_path) == []
    (entry,) = _namespace(tmp_path)["within"]
    assert (entry["emit"], entry["date"]) == ("harvest", "picked_on")
    assert "is set by the profile's statistics on dates" in _unused(result)
    _runs(tmp_path)


def _circle() -> Tuple[str, Dict[str, Any]]:
    """The net weight is bounded by the gross one, which is bounded by the net one."""
    contract = _contract(
        _check("net_kg <= weight_kg AND net_kg <= plot.yield_kg", "net"),
        _check("weight_kg >= net_kg AND weight_kg <= plot.yield_kg", "gross"),
    ).replace(
        "        - { name: weight_kg, type: INT, required: true }\n",
        "        - { name: weight_kg, type: INT, required: true }\n"
        "        - { name: net_kg, type: INT, required: true }\n",
    )
    profile = _profile(None, WEIGHTS)
    profile["tables"]["harvest"]["columns"]["net_kg"] = {"domain": "number"}
    profile["relationships"][0]["expressions"].append(
        _histogram("net_kg", "yield_kg", ["-30", "-10", "0"], [600, 600])
    )
    return contract, profile


@pytest.mark.parametrize("turned", [False, True], ids=["as-listed", "turned"])
def test_of_two_draws_that_wait_for_each_other_the_first_listed_stays(
    tmp_path: Path, turned: bool
) -> None:
    contract, profile = _circle()
    if turned:
        profile["relationships"][0]["expressions"].reverse()
    result = _init(tmp_path, contract, profile)
    assert result.exit_code == 0, result.stderr
    assert _drawn(tmp_path) == [("harvest", "net_kg" if turned else "weight_kg")]
    assert "FLX-6208" in _unused(result, "expressions/1/statistics/0")
    (entry,) = _namespace(tmp_path)["emits"]["harvest"]["fidelity"]["relationships"]
    assert len(entry["expressions"]) == 1
    _runs(tmp_path)


# -- histories and projections stay ---------------------------------------------------------------


def _paid_after_signing() -> Tuple[str, Dict[str, Any]]:
    """An invoice reads the plan's version valid on its date, and is paid after that one was signed."""
    head, tail = contract_with_invoice().split("  - exposeId: invoice\n")
    dated = "        - { name: invoiced_on, type: DATE, required: true }\n"
    assert dated in tail
    paid = "        - { name: paid_on, type: DATE, required: true }\n"
    rule = _check("paid_on >= plan.signed_on")
    tail = tail.replace(dated, f"{dated}{paid}      invariants:\n{rule}\n")
    profile = profile_with_invoice()
    columns = profile["tables"]["invoice"]["columns"]
    columns["paid_on"] = copy.deepcopy(columns["invoiced_on"])
    entry = _days("paid_on", "signed_on", "plan", "invoice", "plan_version", "plan_id")
    return f"{head}  - exposeId: invoice\n{tail}", _joined(profile, entry)


@pytest.mark.parametrize("window", [None, ("2000-01-01", "2030-01-01")], ids=["", "window"])
def test_the_draw_gives_way_and_the_history_stays(
    tmp_path: Path, window: Optional[Tuple[str, str]]
) -> None:
    """A row whose link reaches no version has nothing to draw a required date from (``FLX-3403``)."""
    contract, profile = _paid_after_signing()
    options = {} if window is None else {"window": window}
    result = _init(tmp_path, contract, profile, **options)
    assert result.exit_code == 0, result.stderr
    namespace = _namespace(tmp_path)
    assert [entry["emit"] for entry in namespace["history"]] == ["plan_version"]
    assert [entry["emit"] for entry in namespace["asOf"]] == ["invoice"]
    assert _drawn(tmp_path) == []
    assert "FLX-3403" in _unused(result)
    assert "Rows can then break rule 'bound'" in _unused(result)
    _runs(tmp_path)


def _with_a_refused_seat() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """The paid invoice, beside a second history the plan refuses whatever is drawn."""
    text, profile = _paid_after_signing()
    contract = yaml.safe_load(text)
    (versions,) = [item for item in contract["exposes"] if item["exposeId"] == "plan_version"]
    seat = others._named(versions)
    for entity in seat["semantics"]["entities"]:
        if entity["type"] == "natural":
            entity["expr"] = "account_id"
    contract["exposes"].append(seat)
    return contract, others._both(profile, refused=True)


@pytest.mark.parametrize("window", [None, ("2000-01-01", "2030-01-01")], ids=["", "window"])
def test_a_draw_and_one_of_two_histories_go_and_the_other_history_stays(
    tmp_path: Path, window: Optional[Tuple[str, str]]
) -> None:
    result = _init(tmp_path, *_with_a_refused_seat(), window=window)
    assert result.exit_code == 0, result.stderr
    held = _namespace(tmp_path)
    assert [entry["emit"] for entry in held["history"]] == ["plan_version"]
    assert _drawn(tmp_path) == []
    assert "the plan refuses a bundle in which a rule draws column 'paid_on'" in _unused(result)
    state, note = others._note(result, others.SEAT)
    assert state == "unused" and others.SEAT in note and "paid_on" not in note


def test_a_date_within_its_parents_lifetime_gives_way_before_a_draw(tmp_path: Path) -> None:
    """A date a rule draws differs between the versions of an entity, and a visit's date reads that lifetime.

    Without the draw the run breaks the contract's rule; without the visit's date it only leaves a
    statistic unused.
    """
    mark = "        - { name: renewed_on, type: DATE, required: false }\n"
    rule = _check("enrolled_on >= member.joined_on")
    contract = passes.BY_PASS.replace(mark, f"{mark}      invariants:\n{rule}\n", 1)
    assert contract != passes.BY_PASS
    entry = _days("enrolled_on", "joined_on", "member", "tier_version", "gym_member", "member_id")
    result = _init(tmp_path, contract, _joined(passes._by_pass(), entry))
    assert result.exit_code == 0, result.stderr
    assert _drawn(tmp_path) == [("tier_version", "enrolled_on")]
    assert not _namespace(tmp_path).get("within")
    notes = [str(each.get("note")) for each in result.artifacts["ledger"]["statistics"]]
    assert any("no asOf entry says which version a row reads" in note for note in notes), notes
    _holds(tmp_path)


def test_a_date_that_gave_way_comes_back_when_its_draw_is_held_back(tmp_path: Path) -> None:
    """A rule of the visits reads the date a rule of the passes draws, so the plan refuses that draw too."""
    contract = yaml.safe_load(passes.BY_PASS)
    by_id = {each["exposeId"]: each["contract"] for each in contract["exposes"]}
    by_id["tier_version"]["invariants"] = yaml.safe_load(_check("enrolled_on >= member.joined_on"))
    by_id["visit"]["invariants"] = yaml.safe_load(
        _check("visited_on >= tier.enrolled_on", "after_pass")
    )
    entry = _days("enrolled_on", "joined_on", "member", "tier_version", "gym_member", "member_id")
    result = _init(tmp_path, contract, _joined(passes._by_pass(), entry))
    assert result.exit_code == 0, result.stderr
    assert _drawn(tmp_path) == []
    assert "'after_pass'" in _unused(result) and "break rule 'bound'" in _unused(result)
    assert [each["date"] for each in _namespace(tmp_path)["within"]] == ["visited_on"]
    _planned(tmp_path)


def test_a_column_given_a_version_gives_way_before_a_draw(tmp_path: Path) -> None:
    """A grade set from the date a rule draws differs between versions, so no mood is drawn given it."""
    contract = yaml.safe_load(moods._contract("enrolled_on"))
    (versions,) = [each for each in contract["exposes"] if each["exposeId"] == "tier_version"]
    rule = _check("enrolled_on >= member.joined_on")
    versions["contract"]["invariants"] += yaml.safe_load(rule)
    profile = moods._profile()
    for each in profile["relationships"]:
        each.pop("dates", None)
    entry = _days("enrolled_on", "joined_on", "member", "tier_version", "gym_member", "member_id")
    result = _init(tmp_path, contract, _joined(profile, entry))
    assert result.exit_code == 0, result.stderr
    assert _drawn(tmp_path) == [("tier_version", "enrolled_on")]
    visit = _namespace(tmp_path)["emits"]["visit"]
    assert "given" not in visit["fidelity"]["columns"]["mood"]
    _holds(tmp_path)


def _billed_after_opening() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """A month's bill is dated by the month's own row, and may not come before the account opened."""
    contract = yaml.safe_load(PLANS.read_text(encoding="utf-8"))
    by_id = {expose["exposeId"]: expose for expose in contract["exposes"]}
    by_id["account"]["contract"]["schema"].append(
        {"name": "opened_on", "type": "DATE", "required": True}
    )
    month = by_id["plan_month"]
    month["contract"]["schema"] += [
        {"name": "account_id", "type": "INT", "required": True},
        {"name": "billed_on", "type": "DATE", "required": True},
    ]
    month["contract"]["invariants"] = yaml.safe_load(_check("billed_on >= account.opened_on"))
    month["semantics"]["relationships"].append(
        {
            "name": "account",
            "to": "account",
            "fromColumns": ["account_id"],
            "toColumns": ["account_id"],
            "cardinality": "many_to_one",
        }
    )
    profile = _profile_with("plan_month")
    tables = profile["tables"]
    metrics = tables["plan_month"]["columns"]["month"]["metrics"]
    dated = {"domain": "timestamp", "metrics": metrics}
    tables["account"]["columns"]["opened_on"] = copy.deepcopy(dated)
    tables["plan_month"]["columns"]["billed_on"] = copy.deepcopy(dated)
    tables["plan_month"]["columns"]["account_id"] = copy.deepcopy(
        tables["account"]["columns"]["account_id"]
    )
    entry = _days("billed_on", "opened_on", "account", "plan_month", "account", "account_id")
    return contract, _joined(profile, entry)


def _planned(tmp_path: Path) -> None:
    """``fluxsim plan`` takes the bundle: init used to exit 0 with one that it refuses."""
    made = plan(tmp_path / "bundle", state_dir=tmp_path / "state", profile=tmp_path / "p.json")
    assert made.success, made.stderr


def test_a_date_a_periodic_row_sets_is_not_drawn_too(tmp_path: Path) -> None:
    """Only a plan that lays the projection out refuses this one (``FLX-6203``)."""
    contract, profile = _billed_after_opening()
    result = _init(tmp_path, contract, profile)
    assert result.exit_code == 0, result.stderr
    (entry,) = _namespace(tmp_path)["periods"]
    assert "billed_on" in json.dumps(entry)
    assert _drawn(tmp_path) == []
    why = _unused(result)
    assert "FLX-6203" in why and "column 'billed_on' has more than one source" in why
    _planned(tmp_path)


def test_a_draw_gives_way_before_a_history_file_is_blamed(tmp_path: Path) -> None:
    contract, profile = _billed_after_opening()
    profile["tables"]["plan_version"].pop("history")
    declared = {
        "timeBounds": HISTORY_FILE["timeBounds"],
        "history": copy.deepcopy(HISTORY_FILE["history"]),
        "periods": copy.deepcopy(HISTORY_FILE["periods"]),
    }
    del declared["history"][0]["end"]
    declared["periods"][0]["dates"] = ["billed_on"]
    (tmp_path / "history.yml").write_text(yaml.safe_dump(declared), encoding="utf-8")
    result = _init(tmp_path, contract, profile, history=str(tmp_path / "history.yml"))
    assert result.exit_code == 0, result.stderr
    assert _namespace(tmp_path)["periods"] == declared["periods"]
    assert _drawn(tmp_path) == []
    assert "FLX-6203" in _unused(result)
    _planned(tmp_path)


def test_a_plan_past_its_own_row_budget_refuses_no_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plan that counts the pairs sets that budget itself, and the user's can be larger."""
    contract, profile = _with_columns(LINE), _gym()
    counted: List[Mapping[str, Any]] = []
    real = authoring._count_pairs

    def count(*args: Any) -> None:
        try:
            real(*args)
        except authoring._PeriodsCounted as done:
            counted.append(done.pairs)
            raise

    monkeypatch.setattr(authoring, "_count_pairs", count)
    monkeypatch.setattr(authoring, "_MOST_COUNTED_PAIRS", 1)
    result = _init(tmp_path, contract, profile)
    assert result.exit_code == 0, result.stderr
    assert len(_namespace(tmp_path)["periods"]) == 1
    ((why,),) = [tuple(pairs.values()) for pairs in counted]
    assert "a plan of the bundle could not be made (FLX-3403" in why
    assert "raise the budget with --max-rows" in why
    _planned(tmp_path)


def _with_clubs() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """The gym, beside members and clubs whose memberships hold each pair once: a scale leaves too few pairs."""
    contract = yaml.safe_load(_with_columns(LINE))
    contract["exposes"] += yaml.safe_load(clubs.CONTRACT)["exposes"]
    profile, other = _gym(), clubs._profile()
    profile["tables"].update(other["tables"])
    profile.setdefault("relationships", []).extend(other["relationships"])
    for name, rule in other["disclosureRules"].items():
        profile["disclosureRules"].setdefault(name, rule)
    return contract, profile


@pytest.mark.parametrize("window", [None, ("2000-01-01", "2030-01-01")], ids=["", "window"])
def test_a_refusal_at_the_counting_scale_alone_refuses_no_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, window: Optional[Tuple[str, str]]
) -> None:
    asked: List[Tuple[Optional[str], Optional[str]]] = []
    real = authoring._counting_plan

    def counting(directory: Path, profile: Path, scale: Optional[str]) -> Any:
        emits, refused = real(directory, profile, scale)
        asked.append((scale, None if refused is None else refused.code))
        return emits, refused

    monkeypatch.setattr(authoring, "_counting_plan", counting)
    monkeypatch.setattr(authoring, "_MOST_COUNTED_ENTITIES", 80)
    result = _init(tmp_path, *_with_clubs(), window=window)
    assert result.exit_code == 0, result.stderr
    assert asked == [("0.08", "FLX-3403"), (None, None)]
    assert [entry["emit"] for entry in _namespace(tmp_path)["periods"]] == ["pass_fee"]
    _planned(tmp_path)


@pytest.mark.parametrize(
    ("whole", "rows", "sizes"),
    [
        ("FLX-4005: the grade is below the floor", None, ["0.08", None]),
        ("FLX-3403: raise the budget with --max-rows N (at most 9)", None, ["0.08", None]),
        ("FLX-6203: never asked", 100, ["0.08"]),
    ],
    ids=["grade", "budget", "too-large-to-plan-whole"],
)
def test_what_says_nothing_at_the_full_size_refuses_no_bundle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    whole: str,
    rows: Optional[int],
    sizes: List[Optional[str]],
) -> None:
    asked: List[Optional[str]] = []

    def counting(directory: Path, profile: Path, scale: Optional[str]) -> Any:
        asked.append(scale)
        said = whole if scale is None else "FLX-3403: too few pairs at this scale"
        return {}, authoring._PlanRefuses(said, said[:8])

    monkeypatch.setattr(authoring, "_counting_plan", counting)
    monkeypatch.setattr(authoring, "_MOST_COUNTED_ENTITIES", 80)
    monkeypatch.setattr("flux_engine.generator.periods.RAISE_THE_BUDGET", "raise the budget with")
    if rows is not None:
        monkeypatch.setattr(authoring, "_MOST_WHOLE_ROWS", rows)
    result = _init(tmp_path, _with_columns(LINE), _gym())
    assert result.exit_code == 0, result.stderr
    assert asked == sizes
    assert [entry["emit"] for entry in _namespace(tmp_path)["periods"]] == ["pass_fee"]


def test_a_draw_on_a_periodic_table_that_the_plan_accepts_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(authoring, "_counting_plan", lambda *args: ({}, None))
    result = _init(tmp_path, *_billed_after_opening())
    assert result.exit_code == 0, result.stderr
    assert _drawn(tmp_path) == [("plan_month", "billed_on")]


def _counting_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Have the plan that counts pairs refuse every bundle with periods, at every size."""

    def refused(directory: Path, profile: Path, scale: Optional[str]) -> Any:
        return {}, authoring._PlanRefuses("FLX-6203: stood in for", "FLX-6203")

    monkeypatch.setattr(authoring, "_counting_plan", refused)


def test_a_bundle_the_counting_plan_refuses_is_written_without_its_periods(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _counting_refused(monkeypatch)
    result = _init(tmp_path, _with_columns(LINE), _gym())
    assert result.exit_code == 0, result.stderr
    held = _namespace(tmp_path)
    assert "periods" not in held and [entry["emit"] for entry in held["history"]]


def test_what_the_counting_plan_refuses_names_the_window_and_keeps_its_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _counting_refused(monkeypatch)
    window = ("2000-01-01", "2030-01-01")
    result = _init(tmp_path, _with_columns(LINE), _gym(), window=window)
    assert result.exit_code == 1
    assert "the window given with --window is refused" in result.stderr
    assert "would be refused by `fluxsim plan`: FLX-6203: stood in for" in result.stderr
    assert result.error_code == "FLX-6203"


def test_another_statistic_takes_the_place_of_one_whose_draw_the_plan_refuses(
    tmp_path: Path,
) -> None:
    """The plot's total is a sum of the very weights a rule would draw from it; its yield is not."""
    mark = "        - { name: yield_kg, type: INT, required: true }\n"
    summed = """      invariants:
        - id: plot_total
          derive: total_kg
          aggregate: { function: sum, column: weight_kg, from: harvest, via: plot }
"""
    keys = "    semantics:\n      entities:\n        - { name: plot, type: primary"
    contract = _contract(
        _check("weight_kg <= plot.total_kg", "within_total"),
        _check("weight_kg <= plot.yield_kg", "within_yield"),
    )
    contract = contract.replace(
        mark, mark + mark.replace("yield_kg", "total_kg").replace("true", "false")
    )
    assert keys in contract
    contract = contract.replace(keys, summed + keys, 1)
    profile = _profile()
    profile["tables"]["plot"]["columns"]["total_kg"] = {"domain": "number"}
    profile["tables"]["plot"]["rowCount"] = 200
    children = profile["relationships"][0]
    children["statistics"] = [_statistic([50, 100, 50], False, False, bins=["0", "3", "8", "20"])]
    children["expressions"] = [
        _histogram("weight_kg", parent, ["-20", "-5", "0"], [600, 600])
        for parent in ("total_kg", "yield_kg")
    ]
    result = _init(tmp_path, contract, profile)
    assert result.exit_code == 0, result.stderr
    assert _drawn(tmp_path) == [("harvest", "weight_kg")]
    rules = _namespace(tmp_path)["emits"]["harvest"]["invariants"]
    assert [rule for rule, setting in rules.items() if "generates" in setting] == ["within_yield"]
    assert "FLX-6208" in _unused(result)
    _runs(tmp_path)


@pytest.mark.parametrize("drawn", [False, True], ids=["no-draw", "draw"])
def test_a_grade_below_the_floor_refuses_no_bundle_and_hides_no_draw(
    tmp_path: Path, drawn: bool
) -> None:
    """init writes such a bundle and says that ``plan`` refuses it until the profile releases enough."""
    contract, profile = _billed_after_opening()
    if not drawn:
        profile["relationships"].pop()
    (account,) = [each for each in contract["exposes"] if each["exposeId"] == "account"]
    account["contract"]["schema"][-1]["sensitivity"] = "pii"
    result = _init(tmp_path, contract, profile)
    assert result.exit_code == 0, result.stderr
    assert "FLX-4005" in result.stdout
    assert [entry["emit"] for entry in _namespace(tmp_path)["periods"]] == ["plan_month"]
    assert _drawn(tmp_path) == []
    if drawn:
        assert "FLX-6203" in _unused(result)


# -- what does not give way, and what it costs ----------------------------------------------------


class _Checks:
    """Counts the bundles that are checked, and refuses those *refuse* names a reason for."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, refuse: Any = None) -> None:
        self.made = 0
        real = authoring._check

        def check(files: Any, *args: Any, **options: Any) -> None:
            self.made += 1
            why = None if refuse is None else refuse(b"".join(entry.data for entry in files))
            if why is not None:
                raise authoring.AuthorError(why)
            real(files, *args, **options)

        monkeypatch.setattr(authoring, "_check", check)


def test_a_bundle_the_plan_accepts_is_planned_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checks = _Checks(monkeypatch)
    result = _init(
        tmp_path, _contract(_check("weight_kg <= plot.yield_kg")), _profile(None, WEIGHTS)
    )
    assert result.exit_code == 0, result.stderr
    assert _drawn(tmp_path) == [("harvest", "weight_kg")] and checks.made == 1


def test_a_bundle_refused_for_another_reason_says_so_in_its_own_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checks = _Checks(monkeypatch, lambda _: "FLX-3402: the plots are refused")
    result = _init(tmp_path, *_with_nulls())
    assert result.exit_code == 1
    assert "FLX-3402: the plots are refused" in result.stderr
    assert "weight_kg" not in result.stderr
    assert checks.made == 2, "once as written and once without the draw"
    assert not (tmp_path / "bundle").exists()


def test_the_first_refusal_is_the_one_reported_when_nothing_helps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(files: bytes) -> str:
        layered = b"\n    history:" in files
        return "FLX-6208: with the history" if layered else "FLX-6106: without it"

    checks = _Checks(monkeypatch, refuse)
    result = _init(tmp_path, *_paid_after_signing())
    assert result.exit_code == 1
    assert "FLX-6208: with the history" in result.stderr
    assert "FLX-6106" not in result.stderr
    assert checks.made == 4, "with the history and without it, each with the draw and without"


def test_with_a_window_the_first_refusal_is_reported_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(files: bytes) -> str:
        layered = b"\n    history:" in files
        return "FLX-6208: history (plan_version): no" if layered else "FLX-6106: without it"

    _Checks(monkeypatch, refuse)
    left = authoring._LeftOut(histories={"plan_version": "no"}, refused=frozenset({"plan_version"}))
    monkeypatch.setattr(authoring, "_refused_without_the_window", lambda inputs: left)
    result = _init(tmp_path, *_paid_after_signing(), window=("2000-01-01", "2030-01-01"))
    assert result.exit_code == 1
    assert "FLX-6208: history (plan_version): no" in result.stderr
    assert "FLX-6106" not in result.stderr


def _many(columns: int) -> Tuple[str, Dict[str, Any]]:
    """A harvest of *columns* weights, each bounded by its plot's yield and drawn from a histogram."""
    names = [f"w{index}" for index in range(columns)]
    declared = "".join(
        f"        - {{ name: {name}, type: INT, required: true }}\n" for name in names
    )
    mark = "        - { name: weight_kg, type: INT, required: true }\n"
    rules = [_check(f"{name} <= plot.yield_kg", f"bound_{name}") for name in names]
    contract = _contract(*rules).replace(mark, mark + declared)
    profile = _profile()
    for name in names:
        profile["tables"]["harvest"]["columns"][name] = {"domain": "number"}
    profile["relationships"][0]["expressions"] = [
        _histogram(name, "yield_kg", ["-20", "-5", "0"], [600, 600]) for name in names
    ]
    return contract, profile


@pytest.mark.parametrize("refused", [["w5"], ["w0", "w7"], ["w2", "w3", "w4"]], ids="-".join)
def test_every_draw_the_plan_accepts_comes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: List[str]
) -> None:
    def refuse(files: bytes) -> Optional[str]:
        held = [name for name in refused if f"generates: {name}\n".encode() in files]
        return f"FLX-6210: {held[0]} is refused" if held else None

    checks = _Checks(monkeypatch, refuse)
    result = _init(tmp_path, *_many(8))
    assert result.exit_code == 0, result.stderr
    kept = [f"w{index}" for index in range(8) if f"w{index}" not in refused]
    assert sorted(name for _, name in _drawn(tmp_path)) == kept
    for name in refused:
        note = _unused(result, f"expressions/{name[1:]}/statistics/0")
        assert f"FLX-6210: {name} is refused" in note
    assert checks.made <= 3 + 2 * 3 * len(refused), "by halves, not one plan for each draw"
