# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A contract's ``minChildren`` keeps the children per parent of the foreign key's spread (ADR 0016).

With no histogram of children per parent, a relationship is laid out as its foreign key's spread:
each child picks a parent key from the key's own spread, so a parent's children vary around the
mean. A contract's ``minChildren`` puts the relationship on the counted layout, and its ``counts``
entry takes the children per parent that spread draws, the parents it would leave below the minimum
raised to it. Pinned here, on the gym's members and their visits:

* the entry's ``children`` are the spread's, and a run gives every member at least the minimum
  while keeping the spread's dispersion, not an even share for every member;
* a foreign key whose own histogram leans to some keys keeps that skew in the entry's classes;
* the classes are cited as an assumption, and the key's histogram as used;
* a spread with no class above the minimum gives no shape, and so the entry of the minimum alone;
* the refusal of child rows too few for a minimum chains no exception that holds row counts.
"""

from __future__ import annotations

import collections
import json
import math
import traceback
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.author import children
from flux_engine.core.errors import FluxError

from . import test_history_init as history
from . import test_init_min_children as gym
from . import test_projection_counted as counted
from .test_children import _histogram, _mean, _metric

pytestmark = pytest.mark.integration

_BASE = "/extensions/com.agentics.flux~11/counts/0/"


def _spread_by(tmp_path: Path, name: str, profile: Dict[str, Any], minimum: Any) -> List[int]:
    folder = tmp_path / name
    folder.mkdir()
    gym._written(folder, profile, gym._contract(minimum))
    return gym._visits_per_member(folder)


def _distance(first: List[int], second: List[int]) -> float:
    """The largest gap between the two cumulative shares of members by visits (Kolmogorov)."""
    top = max(max(first), max(second))
    gap = 0.0
    for value in range(top + 1):
        below_first = sum(1 for count in first if count <= value) / len(first)
        below_second = sum(1 for count in second if count <= value) / len(second)
        gap = max(gap, abs(below_first - below_second))
    return gap


@pytest.mark.parametrize("published", ["mean", "none"])
def test_the_minimum_keeps_the_children_per_parent_of_the_key_s_spread(
    tmp_path: Path, published: str
) -> None:
    profile = gym._profile([_mean(5000, 1000)] if published == "mean" else None)
    spread = _spread_by(tmp_path, "spread", profile, None)
    held = _spread_by(tmp_path, "held", profile, 2)
    (entry,) = gym._entries(tmp_path / "held")
    assert entry["minChildren"] == 2
    levels = [int(level) for level in entry["children"]["levels"]]
    assert levels[0] >= 2 and len(levels) > 5
    assert sum(Fraction(text) for text in entry["children"]["levelWeights"]) == 1
    assert sum(held) == 5000 and min(held) >= 2
    # The spread leaves some members with fewer than two; the entry keeps the rest of its shape.
    assert min(spread) < 2
    assert len(set(held)) > 5
    assert _distance(held, spread) < 0.08
    # An even share (every member 5) is far from it.
    assert _distance([5] * 1000, spread) > 0.3


def test_a_key_that_leans_to_some_parents_keeps_its_skew(tmp_path: Path) -> None:
    profile = gym._profile([_mean(5000, 1000)])
    columns = profile["tables"]["visit"]["columns"]["member_id"]
    # Half the visits are to the first hundred members.
    columns["statistics"] = [_histogram(["1", "101", "1000"], [2500, 2500], 5000)]
    held = _spread_by(tmp_path, "held", profile, 2)
    assert min(held) >= 2 and sum(held) == 5000
    counts = collections.Counter(held)
    # A hundred members average 25 visits and the rest under 3: both show in the run.
    assert sum(number for value, number in counts.items() if value >= 15) >= 80
    assert sum(number for value, number in counts.items() if value <= 4) >= 700
    result_folder = tmp_path / "held"
    (entry,) = gym._entries(result_folder)
    assert "bins" in entry["children"] or "levels" in entry["children"]


@pytest.mark.parametrize("published", ["mean", "none"])
def test_the_spread_s_classes_are_assumed_and_the_key_s_histogram_is_used(
    tmp_path: Path, published: str
) -> None:
    profile = gym._profile([_mean(5000, 1000)] if published == "mean" else None)
    profile["tables"]["visit"]["columns"]["member_id"]["statistics"] = [
        _histogram(["1", "101", "1000"], [2500, 2500], 5000)
    ]
    result = gym._written(tmp_path, profile, gym._contract(2))
    register = {item["pointer"]: item for item in gym._namespace(tmp_path)["parameters"]}
    weights = [item for pointer, item in register.items() if pointer.startswith(_BASE + "children")]
    assert weights and all(item["source"] == "assumption" for item in weights)
    assert any("spread" in item["reason"] for item in weights)
    assert register[_BASE + "minChildren"]["source"] == "contract"
    states = {item["pointer"]: item for item in result.artifacts["ledger"]["statistics"]}
    assert states["/tables/visit/columns/member_id/statistics/0"]["state"] == "used"
    assert "spread" in result.stdout


def _emitted(folder: Path) -> Dict[str, List[Any]]:
    """The first column of each member row and the second of each visit row of one run."""
    state = folder / "state"
    outcome = gym.run(folder / "bundle", state_dir=state, profile=folder / "gym.profile.json")
    assert outcome.success, outcome.stderr
    emits = state / "runs" / outcome.artifacts["plan"]["run_id"] / "emits"
    found: Dict[str, List[Any]] = {}
    for name, at in (("member", 0), ("visit", 1)):
        text = (emits / f"{name}.ndjson").read_text(encoding="utf-8")
        found[name] = [json.loads(line)[at] for line in text.splitlines() if line]
    return found


def _per_member(folder: Path) -> List[int]:
    """Each member's visits, over the member keys the run wrote, whatever their span."""
    emitted = _emitted(folder)
    visits = collections.Counter(emitted["visit"])
    return [visits.get(member, 0) for member in emitted["member"]]


def test_parent_keys_spread_wider_than_the_parents_keep_the_spread(tmp_path: Path) -> None:
    # A thousand members whose keys run to 4000: a drawn key lands on the nearest member.
    profile = gym._profile(None)
    profile["tables"]["member"]["columns"]["member_id"]["metrics"]["max"]["value"] = "4000"
    found = {}
    for name, minimum in (("spread", None), ("held", 2)):
        folder = tmp_path / name
        folder.mkdir()
        gym._written(folder, profile, gym._contract(minimum))
        found[name] = _per_member(folder)
    held, spread = found["held"], found["spread"]
    assert len(held) == 1000 and sum(held) == 5000 and min(held) >= 2
    assert max(held) < 25
    assert _distance(held, spread) < 0.08


def test_a_few_parents_that_take_most_children_keep_them(tmp_path: Path) -> None:
    # Ten members take 4,900 of 5,000 visits: their counts and the rest's are written apart.
    profile = gym._profile([_mean(5000, 1000)])
    profile["tables"]["visit"]["columns"]["member_id"]["statistics"] = [
        _histogram(["1", "11", "1000"], [4900, 100], 5000)
    ]
    gym._written(tmp_path, profile, gym._contract(1))
    (entry,) = gym._entries(tmp_path)
    assert "bins" in entry["children"]
    visits = collections.Counter(_emitted(tmp_path)["visit"])
    assert sum(visits.values()) == 5000 and min(visits[key] for key in range(1, 1001)) >= 1
    assert sum(sorted(visits.values(), reverse=True)[:10]) > 2500


def test_parents_the_foreign_key_never_takes_are_given_the_minimum(
    tmp_path: Path,
) -> None:
    # Every visit goes to two hundred of a thousand members: they take about 25 each, and the
    # other eight hundred the minimum (which members, the counted layout chooses).
    profile = gym._profile([_mean(5000, 1000)])
    profile["tables"]["visit"]["columns"]["member_id"]["statistics"] = [
        _histogram(["1", "101", "201"], [2500, 2500], 5000)
    ]
    gym._written(tmp_path, profile, gym._contract(1))
    visits = collections.Counter(_emitted(tmp_path)["visit"])
    counts = [visits[key] for key in range(1, 1001)]
    assert min(counts) >= 1 and sum(counts) == 5000
    assert sum(1 for count in counts if count == 1) > 700
    assert sum(1 for count in counts if count >= 15) > 150


def test_a_stretch_short_of_the_parent_s_keys_gives_the_rest_no_child() -> None:
    # Two of ten keys take every child: eight parents in ten have none.
    shape = children.spread_classes([(1, 2, Fraction(2))], 10, 10)
    assert shape is not None
    assert shape[0][0] == 0 and abs(shape[0][2] - Fraction(8, 10)) < Fraction(1, 10)


def test_the_bins_keep_the_heavy_counts_apart() -> None:
    weights = [Fraction(90, 100)] + [Fraction(1, 1000)] * 100
    weights[0] += 1 - sum(weights)
    classes = [(count, count, weight) for count, weight in zip(range(1, 102), weights, strict=True)]
    floored = children.floor_spread(classes, 1)
    assert floored is not None
    edges = [int(edge) for edge in floored["bins"]]
    assert len(edges) - 1 <= children.MOST_BUCKETS and edges[:2] == [1, 2]
    assert edges[-1] == 101 and edges == sorted(set(edges))
    assert sum(Fraction(text) for text in floored["binWeights"]) == 1


def test_a_run_of_counts_no_class_holds_is_not_spread_over() -> None:
    # A hundred keys of one child each beside a hundred of a thousand: two clusters far apart.
    shape = children.spread_classes([(1, 100, Fraction(100)), (101, 100, Fraction(100_000))], 200)
    assert shape is not None
    floored = children.floor_spread(shape, 1)
    assert floored is not None and "bins" in floored
    edges = [int(edge) for edge in floored["bins"]]
    weights = [Fraction(text) for text in floored["binWeights"]]
    for low, high, weight in zip(edges, edges[1:], weights, strict=False):
        # A bin over hundreds of counts holds next to no parents.
        assert high - low < 100 or weight < Fraction(1, 1000)


def test_a_last_count_alone_takes_the_count_below_it_from_a_gap() -> None:
    classes = [(count, count, Fraction(1, 40)) for count in range(1, 41)]
    classes[-1] = (100, 100, Fraction(1, 40))
    floored = children.floor_spread(classes, 1)
    assert floored is not None
    edges = [int(edge) for edge in floored["bins"]]
    assert edges[-2:] == [99, 100]
    assert Fraction(floored["binWeights"][-1]) == Fraction(1, 40)
    assert Fraction(floored["binWeights"][-2]) == 0


def test_the_shape_of_a_spread_is_deterministic(tmp_path: Path) -> None:
    profile = gym._profile([_mean(5000, 1000)])
    for name in ("first", "second"):
        folder = tmp_path / name
        folder.mkdir()
        gym._written(folder, profile, gym._contract(3))
    assert gym._entries(tmp_path / "first") == gym._entries(tmp_path / "second")


def test_a_spread_s_classes_of_many_counts_are_written_as_bins() -> None:
    # Two hundred keys share a hundred thousand children: about 500 each, in a wide band.
    shape = children.spread_classes([(1, 200, Fraction(100_000))], 200)
    assert shape is not None
    floored = children.floor_spread(shape, 400)
    assert floored is not None
    assert "bins" in floored and len(floored["binWeights"]) <= children.MOST_BUCKETS
    assert sum(Fraction(text) for text in floored["binWeights"]) == 1
    edges = [int(edge) for edge in floored["bins"]]
    assert edges == sorted(set(edges))


def test_a_spread_with_no_class_at_the_minimum_gives_no_shape() -> None:
    shape = children.spread_classes([(1, 1000, Fraction(1000))], 1000)
    assert shape is not None
    assert children.floor_spread(shape, 40) is None


def test_one_key_per_bucket_gives_it_all_of_the_bucket_s_children() -> None:
    shape = children.spread_classes([(1, 1, Fraction(7)), (2, 1, Fraction(3))], 2)
    assert shape == [(3, 3, Fraction(1, 2)), (7, 7, Fraction(1, 2))]


def test_a_thin_tail_is_added_to_the_class_next_to_it() -> None:
    # Three keys share three children: 0, 1, 2 or 3 children, by 8, 12, 6 and 1 in 27.
    shape = children.spread_classes([(1, 3, Fraction(3))], 3)
    assert shape is not None
    assert [count for count, _, _ in shape] == [0, 1, 2]
    expected = [Fraction(8, 27), Fraction(12, 27), Fraction(7, 27)]
    assert all(
        abs(item[2] - want) < Fraction(1, 10**9) for item, want in zip(shape, expected, strict=True)
    )


def test_both_thin_tails_are_added_to_the_classes_next_to_them() -> None:
    # Ten keys share a hundred children: a binomial of 100 picks with a chance of one in ten.
    shape = children.spread_classes([(1, 10, Fraction(100))], 10)
    assert shape is not None
    first, last = shape[0][0], shape[-1][0]
    assert first > 0 and last < 100

    def chance(count: int) -> Fraction:
        return math.comb(100, count) * Fraction(1, 10) ** count * Fraction(9, 10) ** (100 - count)

    expected = [chance(count) for count in range(first, last + 1)]
    expected[0] += sum(chance(count) for count in range(first))
    expected[-1] += sum(chance(count) for count in range(last + 1, 101))
    assert [count for count, _, _ in shape] == list(range(first, last + 1))
    assert all(
        abs(item[2] - want) < Fraction(1, 10**8) for item, want in zip(shape, expected, strict=True)
    )


def test_a_stretch_of_few_keys_beside_many_keeps_a_parent() -> None:
    # One key of five children beside a thousand keys: ten parents, so the one key is one of eleven.
    shape = children.spread_classes([(1, 1, Fraction(5)), (2, 1000, Fraction(1000))], 10)
    assert shape is not None and sum(weight for _, _, weight in shape) == 1
    (five,) = [weight for count, _, weight in shape if count == 5]
    assert abs(five - Fraction(1, 11)) < Fraction(1, 10**6)


def test_a_bucket_s_children_are_rounded_to_whole_picks() -> None:
    assert children.spread_classes([(1, 1, Fraction(7, 2))], 1) == [(4, 4, Fraction(1))]


def test_parents_that_average_very_many_children_are_given_their_mean() -> None:
    assert children.spread_classes([(1, 2, Fraction(30_000))], 2) == [(15_000, 15_000, Fraction(1))]


def test_a_hot_stretch_of_keys_is_worked_out_quickly() -> None:
    # Ten keys hold a million children beside a thousand keys of one each.
    shape = children.spread_classes([(1, 1000, Fraction(1000)), (1001, 10, Fraction(10**6))], 1010)
    assert shape is not None
    assert all(len(str(weight.denominator)) <= 10 for _, _, weight in shape)
    assert sum(weight for _, _, weight in shape) == 1


@pytest.mark.parametrize("asked", ["rows", "shape"])
def test_a_refusal_for_too_few_child_rows_chains_no_counts(asked: str) -> None:
    with pytest.raises(FluxError) as caught:
        if asked == "rows":
            children.check_child_rows("visit_to_member", 10, 1000, 2)
        else:
            children._holds_minimum(9, 10, 1000, 2, (2, "visit_to_member"))
    error = caught.value
    assert error.__cause__ is None and error.__suppress_context__
    # What a FLUX_DEBUG traceback prints: the refusal alone, not the shortfall it replaced.
    shown = "".join(traceback.format_exception(error))
    assert "During handling" not in shown and "direct cause" not in shown
    assert "N = " not in shown and "eligible parent" not in shown


def test_the_parents_below_the_minimum_are_given_the_minimum() -> None:
    classes = [(0, 0, Fraction(1, 4)), (1, 1, Fraction(1, 4)), (3, 3, Fraction(1, 2))]
    assert children.floor_spread(classes, 2) == {
        "levels": ["2", "3"],
        "levelWeights": ["0.5", "0.5"],
    }
    held = [(1, 1, Fraction(1, 4)), (2, 2, Fraction(1, 4)), (3, 3, Fraction(1, 2))]
    assert children.floor_spread(held, 2) == {"levels": ["2", "3"], "levelWeights": ["0.5", "0.5"]}


def test_a_one_to_one_relationship_keeps_the_minimum_alone(tmp_path: Path) -> None:
    contract = gym._contract(1).replace("many_to_one", "one_to_one")
    gym._written(tmp_path, gym._profile(None, visits=1000), contract)
    assert gym._entries(tmp_path) == [
        {"emit": "visit", "relationship": "visit_to_member", "minChildren": 1}
    ]


def test_a_key_s_published_bounds_that_narrow_its_spread_are_used(tmp_path: Path) -> None:
    profile = gym._profile(None)
    metrics = profile["tables"]["visit"]["columns"]["member_id"]["metrics"]
    metrics["min"], metrics["max"] = _metric("min/1", "1"), _metric("max/1", "500")
    result = gym._written(tmp_path, profile, gym._contract(2))
    states = {item["pointer"]: item for item in result.artifacts["ledger"]["statistics"]}
    for side in ("min", "max"):
        found = states[f"/tables/visit/columns/member_id/metrics/{side}"]
        assert found["state"] == "used" and "spread" in found["note"]


_HISTORY_RELATIONSHIP = "          cardinality: many_to_one\n  - exposeId: plan_invoice"


def test_a_history_s_own_key_does_not_keep_the_spread(tmp_path: Path) -> None:
    contract = counted.COUNTED.replace(
        _HISTORY_RELATIONSHIP,
        _HISTORY_RELATIONSHIP.replace("\n", "\n          minChildren: 2\n", 1),
        1,
    )
    profile = counted._profile(snapshot_children=False)
    columns = profile["tables"]["plan_version"]["columns"]["account_id"]
    columns["statistics"] = [history._bins(["1", "101", "400"], [500, 500], 1000)]
    result = history._init(tmp_path, profile, contract)
    assert result.exit_code == 0, result.stderr
    assert [entry.get("parent") for entry in history._entries(tmp_path)] == [
        {"relationship": "account", "minChildren": 2}
    ]
    states = history._states(result)
    assert states["/tables/plan_version/columns/account_id/statistics/0"]["state"] == "unused"


def test_a_projected_snapshot_gives_its_history_s_parent_the_minimum_alone(
    tmp_path: Path,
) -> None:
    lines = counted.COUNTED.splitlines(keepends=True)
    assert "cardinality" in lines[101]
    lines[101] += "          minChildren: 2\n"
    result = history._init(tmp_path, counted._profile(snapshot_children=False), "".join(lines))
    assert result.exit_code == 0, result.stderr
    assert [entry.get("parent") for entry in history._entries(tmp_path)] == [
        {"relationship": "account", "minChildren": 2}
    ]
    assert "counts" not in history._namespace(tmp_path)
