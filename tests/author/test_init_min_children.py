# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` writes the ``minChildren`` a contract relationship declares (ADR 0016).

A relationship declared on the child expose may carry ``minChildren``: every parent row has at
least that many child rows through it. Pinned here, on a gym's members and their visits, through
``fluxsim init`` and a run:

* with a published histogram of children per parent, the ``counts`` entry's ``minChildren`` is the
  larger of the contract's and the profile's, and a class whose every count is below it takes no
  weight;
* with no histogram, or no relationship entry at all, the entry holds ``minChildren`` and the
  children per parent of the foreign key's spread, and the foreign key declares no draw of its own
  (``test_init_min_children_spread.py``);
* child rows too few for the minimum, or a histogram whose top count is below it, are refused
  (``FLX-3403``) naming the relationship;
* a run gives every member at least that many visits;
* the number is cited as resting on the contract, and a contract with no ``minChildren`` (or one of
  0) writes the bundle it always did;
* a relationship the layout may not place says why its minimum is not laid out, and a history's
  parent carries the minimum.
"""

from __future__ import annotations

import collections
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import pytest
import yaml

from flux_engine.cli._init import run_init
from flux_engine.stages.run import run

from ._written import generated
from .test_children import BINS, PARENTS, _histogram, _mean
from .test_children import _profile as _shop_profile

pytestmark = pytest.mark.integration


NAMESPACE = "com.agentics.flux/1"
MANY = "1-3-0"

CONTRACT = """\
fluidVersion: "0.7.7"
kind: DataProduct
id: gym.visits
name: Gym visits
metadata:
  owner:
    team: gym-team
exposes:
  - exposeId: member
    kind: table
    binding:
      platform: local
      format: parquet
      location: { path: ./out/member.parquet }
    contract:
      schema:
        - { name: member_id, type: INT, required: true }
    semantics:
      entities:
        - { name: member, type: primary, expr: member_id }
  - exposeId: visit
    kind: table
    binding:
      platform: local
      format: parquet
      location: { path: ./out/visit.parquet }
    contract:
      schema:
        - { name: visit_id, type: INT, required: true }
        - { name: member_id, type: INT, required: true }
    semantics:
      entities:
        - { name: visit, type: primary, expr: visit_id }
      relationships:
        - name: visit_to_member
          to: member
          fromColumns: [member_id]
          toColumns: [member_id]
          cardinality: many_to_one
"""

_RENAMED = (
    ("customer_id", "member_id"),
    ("order_id", "visit_id"),
    ("customer", "member"),
    ("orders", "visit"),
)


def _contract(minimum: Optional[Union[int, str]] = 2) -> str:
    if minimum is None:
        return CONTRACT
    return CONTRACT.replace(
        "          cardinality: many_to_one\n",
        f"          cardinality: many_to_one\n          minChildren: {minimum}\n",
    )


def _profile(
    statistics: Optional[List[Dict[str, Any]]] = None,
    *,
    structural: Optional[List[str]] = None,
    visits: int = 5000,
) -> Dict[str, Any]:
    """The gym's profile: 1,000 members and *visits* visits, with *statistics* of the relationship.

    ``None`` publishes no relationship at all.
    """
    shop = _shop_profile(statistics or [])
    text = json.dumps(shop)
    for old, new in _RENAMED:
        text = text.replace(old, new)
    found: Dict[str, Any] = json.loads(text)
    found["tables"]["visit"]["rowCount"] = visits
    if statistics is None:
        found["relationships"] = []
    elif structural is not None:
        found["_schemaURL"] = found["_schemaURL"].replace("1-0-0", MANY)
        found["relationships"][0]["structural"] = structural
    return found


def _init(tmp_path: Path, profile: Dict[str, Any], contract: Optional[str] = None) -> Any:
    (tmp_path / "gym.fluid.yaml").write_text(
        _contract() if contract is None else contract, encoding="utf-8"
    )
    (tmp_path / "gym.profile.json").write_text(json.dumps(profile), encoding="utf-8")
    return run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "gym.fluid.yaml"),
        profile=str(tmp_path / "gym.profile.json"),
    )


def _written(tmp_path: Path, profile: Dict[str, Any], contract: Optional[str] = None) -> Any:
    result = _init(tmp_path, profile, contract)
    assert result.exit_code == 0, result.stderr
    return result


def _namespace(tmp_path: Path) -> Dict[str, Any]:
    text = (tmp_path / "bundle" / "simulation.flux.yml").read_text(encoding="utf-8")
    block: Dict[str, Any] = yaml.safe_load(text)["extensions"][NAMESPACE]
    return block


def _entries(tmp_path: Path) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = _namespace(tmp_path).get("counts", [])
    return found


def _visits_per_member(tmp_path: Path) -> List[int]:
    state = tmp_path / "state"
    outcome = run(tmp_path / "bundle", state_dir=state, profile=tmp_path / "gym.profile.json")
    assert outcome.success, outcome.stderr
    run_id = outcome.artifacts["plan"]["run_id"]
    rows = (state / "runs" / run_id / "emits" / "visit.ndjson").read_text(encoding="utf-8")
    counts = collections.Counter(json.loads(line)[1] for line in rows.splitlines() if line)
    return [counts.get(key, 0) for key in range(1, 1001)]


def test_the_larger_of_the_contract_s_and_the_profile_s_minimum_is_written(
    tmp_path: Path,
) -> None:
    _written(tmp_path, _profile([_histogram(BINS, PARENTS, 1000)]))
    (entry,) = _entries(tmp_path)
    assert entry["minChildren"] == 2
    weights = entry["children"]["binWeights"]
    # The classes of none and of one child are below the minimum: they hold no parent.
    assert weights[:2] == ["0", "0"]
    assert sum(float(weight) for weight in weights) == pytest.approx(1.0)
    columns = _namespace(tmp_path)["emits"]["visit"]["fidelity"]["columns"]
    assert "member_id" not in columns


def test_a_class_straddling_the_minimum_keeps_its_weight(tmp_path: Path) -> None:
    _written(tmp_path, _profile([_histogram(BINS, PARENTS, 1000)]), _contract(4))
    (entry,) = _entries(tmp_path)
    # Classes 0, 1, 2 and 3 are below 4; the class of 3 to 4 reaches it and keeps its weight.
    assert entry["children"]["binWeights"][:3] == ["0", "0", "0"]
    assert float(entry["children"]["binWeights"][3]) > 0


def test_childless_and_a_larger_contract_minimum_take_the_larger(tmp_path: Path) -> None:
    profile = _profile([_histogram(BINS, PARENTS, 1000)], structural=["childless"])
    _written(tmp_path, profile, _contract(3))
    assert _entries(tmp_path)[0]["minChildren"] == 3


def test_childless_alone_still_writes_a_minimum_of_one(tmp_path: Path) -> None:
    profile = _profile([_histogram(BINS, PARENTS, 1000)], structural=["childless"])
    _written(tmp_path, profile, _contract(None))
    assert _entries(tmp_path)[0]["minChildren"] == 1


def _spread_entry(entries: List[Dict[str, Any]], minimum: int) -> Dict[str, Any]:
    """The one entry, of the minimum and the foreign key's spread from it up."""
    (entry,) = entries
    assert set(entry) == {"emit", "relationship", "minChildren", "children"}
    assert (entry["emit"], entry["relationship"]) == ("visit", "visit_to_member")
    assert entry["minChildren"] == minimum
    assert entry["children"]["levels"][0] == str(minimum)
    return entry


def test_a_relationship_with_no_histogram_gets_an_entry_of_its_minimum_and_its_key_s_spread(
    tmp_path: Path,
) -> None:
    result = _written(tmp_path, _profile([_mean(5000, 1000)]))
    _spread_entry(_entries(tmp_path), 2)
    columns = _namespace(tmp_path)["emits"]["visit"]["fidelity"]["columns"]
    assert "member_id" not in columns
    state = {entry["pointer"]: entry for entry in result.artifacts["ledger"]["statistics"]}
    assert state["/relationships/0/statistics/0"]["state"] == "unused"
    assert "minChildren" in result.stdout


def test_a_profile_with_no_relationship_at_all_still_writes_the_minimum(tmp_path: Path) -> None:
    _written(tmp_path, _profile(None))
    _spread_entry(_entries(tmp_path), 2)


@pytest.mark.parametrize("published", [True, False])
def test_a_run_gives_every_member_at_least_the_minimum(tmp_path: Path, published: bool) -> None:
    profile = _profile([_histogram(BINS, PARENTS, 1000)] if published else None)
    _written(tmp_path, profile)
    counts = _visits_per_member(tmp_path)
    assert sum(counts) == 5000
    assert min(counts) >= 2


def test_the_number_is_cited_as_resting_on_the_contract(tmp_path: Path) -> None:
    for name, profile in (
        ("alone", _profile(None)),
        ("histogram", _profile([_histogram(BINS, PARENTS, 1000)])),
    ):
        folder = tmp_path / name
        folder.mkdir()
        _written(folder, profile)
        register = _namespace(folder)["parameters"]
        (found,) = [item for item in register if item["pointer"].endswith("/counts/0/minChildren")]
        assert found["source"] == "contract"
        assert found["contract"]["pointer"] == "/exposes/1/semantics/relationships/0/minChildren"


def test_child_rows_too_few_for_the_minimum_are_refused(tmp_path: Path) -> None:
    for name, profile in (
        ("alone", _profile(None)),
        ("histogram", _profile([_histogram(BINS, PARENTS, 1000)])),
    ):
        folder = tmp_path / name
        folder.mkdir()
        result = _init(folder, profile, _contract(6))  # 5,000 visits cannot give 1,000 members 6
        assert result.exit_code == 1
        assert result.error_code == "FLX-3403"
        assert "visit_to_member" in result.stderr and "minChildren: 6" in result.stderr
        assert "the child rows cannot give every parent that many" in result.stderr
        # The refusal names the relationship and the minimum, and no row count of the profile.
        for count in ("5000", "5,000", "1000", "1,000"):
            assert count not in result.stderr


@pytest.mark.parametrize("published", [True, False])
@pytest.mark.parametrize("cardinality", ["many_to_one", "one_to_one"])
def test_a_minimum_too_long_to_print_is_refused_not_a_crash(
    tmp_path: Path, published: bool, cardinality: str
) -> None:
    # 4,300 digits, the longest integer the contract reader takes: the minimum times the
    # members is too long to print, so it is refused before any message holds it.
    contract = _contract("9" * 4300).replace("many_to_one", cardinality)
    profile = _profile([_histogram(BINS, PARENTS, 1000)] if published else None)
    result = _init(tmp_path, profile, contract)
    assert result.exit_code == 1
    assert "FLX-3005" in result.stderr and "minChildren" in result.stderr
    assert "9" * 100 not in result.stderr


def test_a_histogram_whose_top_count_is_below_the_minimum_is_refused(tmp_path: Path) -> None:
    # 1,000 members with at most 3 visits each, while 4 is asked of each: the 5,000 visits are
    # enough, the histogram's shape is not.
    shape = _histogram(["0", "1", "2", "3"], [100, 300, 600], 1000)
    result = _init(tmp_path, _profile([shape, _mean(1500, 1000)]), _contract(4))
    assert result.exit_code == 1 and result.error_code == "FLX-3403"
    assert "visit_to_member" in result.stderr
    assert "minChildren: 4" in result.stderr
    assert "above the most children the profile's histogram allows" in result.stderr
    assert "(3)" not in result.stderr


def test_a_contract_without_a_minimum_writes_what_it_always_did(tmp_path: Path) -> None:
    for name, minimum in (("absent", None), ("zero", 0)):
        folder = tmp_path / name
        folder.mkdir()
        _written(folder, _profile([_histogram(BINS, PARENTS, 1000)]), _contract(minimum))
    # The contract text differs by its one line, so the documents that pin its digest do too:
    # what the bundle generates from is the same.
    first, second = (generated(_namespace(tmp_path / name)) for name in ("absent", "zero"))
    assert first == second
    assert "minChildren" not in _entries(tmp_path / "absent")[0]
    assert _entries(tmp_path / "absent") == _entries(tmp_path / "zero")


def test_a_relationship_the_layout_may_not_place_says_why_its_minimum_is_not_laid_out(
    tmp_path: Path,
) -> None:
    contract = _contract().replace(
        "        - { name: member_id, type: INT, required: true }\n    semantics:\n      entities:\n        - { name: visit",
        "        - { name: member_id, type: INT, required: false }\n    semantics:\n      entities:\n        - { name: visit",
    )
    assert contract != _contract()
    profile = _profile(None)
    profile["tables"]["visit"]["columns"]["member_id"]["metrics"]["nullCount"] = {
        **profile["tables"]["visit"]["columns"]["member_id"]["metrics"]["count"],
        "definition": "nullCount/1",
        "value": 250,
    }
    result = _written(tmp_path, profile, contract)
    assert _entries(tmp_path) == []
    assert "minChildren 2 is not laid out" in result.stdout
    assert "nullFraction" in result.stdout


def test_a_history_s_parent_carries_the_minimum(tmp_path: Path) -> None:
    from .test_history_init import CONTRACT as PLANS
    from .test_history_init import _entries as history_entries
    from .test_history_init import _init as init_plans
    from .test_history_init import _profile as plans_profile

    text = PLANS.read_text(encoding="utf-8").replace(
        "          cardinality: many_to_one\n",
        "          cardinality: many_to_one\n          minChildren: 1\n",
        1,
    )
    result = init_plans(tmp_path, plans_profile(), text)
    (entry,) = history_entries(tmp_path)
    assert entry["parent"]["minChildren"] == 1
    assert entry["parent"]["relationship"] == "account"
    # The minimum counts entities, each with its own versions: more than versions alone need.
    assert "at least that many entities, not versions" in result.stdout


def test_a_history_s_entities_too_few_for_the_minimum_are_refused(tmp_path: Path) -> None:
    from .test_history_init import CONTRACT as PLANS
    from .test_history_init import _profile as plans_profile

    text = PLANS.read_text(encoding="utf-8").replace(
        "          cardinality: many_to_one\n",
        "          cardinality: many_to_one\n          minChildren: 2\n",
        1,
    )
    (tmp_path / "plans.fluid.yml").write_text(text, encoding="utf-8")
    (tmp_path / "plans.profile.json").write_text(json.dumps(plans_profile()), encoding="utf-8")
    result = run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "plans.fluid.yml"),
        profile=str(tmp_path / "plans.profile.json"),
    )
    assert result.exit_code == 1 and result.error_code == "FLX-3403"
    assert "relationship 'account'" in result.stderr and "minChildren: 2" in result.stderr
    assert "N =" not in result.stderr and "e =" not in result.stderr


def test_a_minimum_only_side_of_an_association_table_lists_the_other_side_s_grouping_unused(
    tmp_path: Path,
) -> None:
    from tests.bundles import init_from_texts

    from .test_association_init import NAMES, SEGMENTED, _segmented
    from .test_association_init import _run as run_association

    # The clubs have no profile relationship, so their side holds the contract's minimum alone;
    # the members' side is counted and grouped by segment. Both sides are counted, so the table is
    # an association table and the grouping is passed over.
    profile = _segmented()
    del profile["relationships"][1]
    contract = SEGMENTED.replace(
        "          toColumns: [club_id]\n          cardinality: many_to_one\n",
        "          toColumns: [club_id]\n          cardinality: many_to_one\n          minChildren: 1\n",
    )
    assert contract != SEGMENTED
    result = init_from_texts(tmp_path, contract, profile, NAMES)
    assert result.exit_code == 0, result.stderr
    namespace = _namespace(tmp_path)
    assert [item["emit"] for item in namespace["associations"]] == ["membership"]
    member = next(
        item for item in namespace["counts"] if item["relationship"] == "membership_to_member"
    )
    assert "given" not in member and "childrenGiven" not in member
    states = {item["pointer"]: item for item in result.artifacts["ledger"]["statistics"]}
    grouped = states["/relationships/0/statistics/2"]
    assert grouped["state"] == "unused" and "stub by stub" in grouped["note"]
    assert run_association(tmp_path)


def _plans(minimum: int, *, into_history: bool) -> Any:
    from .test_projection_counted import COUNTED
    from .test_projection_counted import _profile as counted_profile

    which = 2 if into_history else 3
    parts = COUNTED.split("          cardinality: many_to_one\n")
    text = parts[0]
    for position, part in enumerate(parts[1:], 1):
        text += "          cardinality: many_to_one\n"
        if position == which:
            text += f"          minChildren: {minimum}\n"
        text += part
    return text, counted_profile


def _plans_init(tmp_path: Path, text: str, profile: Dict[str, Any]) -> Any:
    (tmp_path / "plans.fluid.yml").write_text(text, encoding="utf-8")
    (tmp_path / "plans.profile.json").write_text(json.dumps(profile), encoding="utf-8")
    return run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "plans.fluid.yml"),
        profile=str(tmp_path / "plans.profile.json"),
    )


def test_a_minimum_into_a_table_with_a_history_is_a_note_whatever_the_profile_publishes(
    tmp_path: Path,
) -> None:
    from .test_projection_counted import _bins

    text, counted_profile = _plans(2, into_history=True)
    profile = counted_profile(snapshot_children=False)
    profile["relationships"].append(
        {
            "parent": {"table": "plan_version", "columns": ["plan_id"]},
            "child": {"table": "plan_invoice", "columns": ["plan_id"]},
            "statistics": [_bins(["0", "1", "2", "3", "6"], [200, 300, 300, 200], 1000)],
        }
    )
    result = _plans_init(tmp_path, text, profile)
    assert result.exit_code == 0, result.stderr
    assert "plan_invoice.plan: minChildren 2 is not laid out" in result.stdout


def test_a_minimum_only_entry_on_a_snapshot_reaches_the_history_s_parent(tmp_path: Path) -> None:
    text, counted_profile = _plans(2, into_history=False)
    result = _plans_init(tmp_path, text, counted_profile(snapshot_children=False))
    assert result.exit_code == 0, result.stderr
    from .test_history_init import _entries as history_entries

    (entry,) = history_entries(tmp_path)
    assert entry["parent"]["minChildren"] == 2
    assert "counts" not in _namespace(tmp_path)
    assert "the statistic gives no children per parent" not in result.stdout


def test_a_parent_keeping_its_own_children_still_takes_the_contract_s_minimum(
    tmp_path: Path,
) -> None:
    text, counted_profile = _plans(2, into_history=False)
    profile = counted_profile(history_children=True, snapshot_children=False)
    result = _plans_init(tmp_path, text, profile)
    assert result.exit_code == 0, result.stderr
    from .test_history_init import _entries as history_entries

    (entry,) = history_entries(tmp_path)
    assert "children" in entry["parent"]
    assert entry["parent"]["minChildren"] == 2
    assert "the contract's minChildren 2 as the least children of each" in result.stdout


def test_a_withheld_class_takes_what_the_published_counts_leave_not_what_the_minimum_empties() -> (
    None
):
    from flux_engine.author.children import count_children

    histogram = _histogram(BINS, PARENTS, 1000)
    withheld = json.loads(json.dumps(histogram))
    withheld["groups"][0]["cellStatus"] = ["F", "F", "F", "S", "F", "F", "F"]

    def weights(statistic: Dict[str, Any], minimum: int) -> List[str]:
        counted = count_children(
            {"statistics": [statistic]},
            ("relationships", "0"),
            5000,
            1000,
            minimum_cell=10,
            fractional_bits=16,
            contract_minimum=minimum,
            name="visit_to_member",
        )
        assert counted is not None
        return list(counted.members["children"]["binWeights"])

    # The withheld class holds the 200 parents the published counts leave of 1,000: the two
    # classes the minimum empties are published, so they are not spare parents.
    assert weights(withheld, 2) == weights(histogram, 2)
    assert weights(withheld, 4) == weights(histogram, 4)
    assert weights(withheld, 0) == weights(histogram, 0)


def test_a_withheld_class_the_minimum_empties_takes_no_weight() -> None:
    from flux_engine.author.children import count_children

    histogram = _histogram(BINS, PARENTS, 1000)
    histogram["groups"][0]["cellStatus"] = ["F", "S", "F", "F", "F", "F", "F"]
    counted = count_children(
        {"statistics": [histogram]},
        ("relationships", "0"),
        5000,
        1000,
        minimum_cell=10,
        fractional_bits=16,
        contract_minimum=2,
        name="visit_to_member",
    )
    assert counted is not None
    weights = counted.members["children"]["binWeights"]
    assert weights[:2] == ["0", "0"]
    assert sum(float(weight) for weight in weights) == pytest.approx(1.0)


def test_childless_note_states_the_minimum_actually_written(tmp_path: Path) -> None:
    notes = {}
    for name, minimum in (("larger", 3), ("alone", None)):
        folder = tmp_path / name
        folder.mkdir()
        profile = _profile([_histogram(BINS, PARENTS, 1000)], structural=["childless"])
        result = _written(folder, profile, _contract(minimum))
        (found,) = [
            item
            for item in result.artifacts["ledger"]["statistics"]
            if item["pointer"] == "/relationships/0/structural"
        ]
        notes[name] = found["note"]
    assert notes["larger"] == "childless: written as minChildren 3 on the counts entry"
    assert notes["alone"] == "childless: written as minChildren 1 on the counts entry"


def test_a_histogram_the_layout_cannot_read_falls_back_without_a_minimum(tmp_path: Path) -> None:
    """With no minimum, a histogram whose edge the layout cannot hold lays its key out as before."""
    huge = ["0", "1", str(10**19), str(2 * 10**19)]
    _written(tmp_path, _profile([_histogram(huge, [100, 500, 400], 1000)]), _contract(None))
    assert _entries(tmp_path) == []


def test_a_minimum_above_every_populated_class_writes_the_key_s_spread(tmp_path: Path) -> None:
    # Every member the profile shows has 0 or 1 visit, and the contract asks for 3.
    counts = [500, 500] + [0] * (len(BINS) - 3)
    quiet = tmp_path / "quiet"
    quiet.mkdir()
    _written(quiet, _profile(None), _contract(3))
    result = _written(tmp_path, _profile([_histogram(BINS, counts, 1000)]), _contract(3))
    _spread_entry(_entries(tmp_path), 3)
    assert _entries(tmp_path) == _entries(quiet)
    states = {item["pointer"]: item for item in result.artifacts["ledger"]["statistics"]}
    assert states["/relationships/0/statistics/0"]["state"] == "unused"
