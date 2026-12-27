# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` writes the history of a table as an exact profile publishes it.

An exact profile withholds the ends of a column that few records hold, publishes a mean beside each
number column's histogram, and counts pairs of categorical columns. Pinned here, through
``run_init``, the plan and the run (ADR 0017, amendment of 2026-12-24):

* a whole-number key whose bins, cut to its published mean, hold fewer values than the history has
  entities takes the published bins back, and its mean is not scored;
* an outer bin of the first starts the profile leaves open is cut at the window, keeps its count,
  and the report says that the days inside it are not known;
* a pair plan refuses beside a history file is left out: one of a column the file tracks, or one
  that draws the column its entities end on given another.
"""

from __future__ import annotations

import copy
import json
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from flux_engine.author.columns import SHAPED_REASON

from . import test_history_init as inferred
from . import test_init_history_file as declared
from . import test_init_history_without_lengths as released
from ._written import applied_and_verified, emitted_rows
from .test_history_int_key_bins import _binned

pytestmark = pytest.mark.integration

#: The first instant of the year 1 and the last of the year 9999: the ends of a profiler's ladder.
OPEN_LOW, OPEN_HIGH = "-62135596800000", "253402300799999"
KEY = "/tables/plan_version/columns/plan_id/statistics"


def _said(result: Any) -> str:
    return " ".join(result.stdout.split())


def _keyed(edges: List[str], counts: List[int], mean: int) -> Dict[str, Any]:
    """The history profile, its natural key published as a histogram and a mean, with no min or max."""
    profile = _binned(counts, mean, edges)
    del profile["tables"]["plan_version"]["columns"]["plan_id"]["metrics"]
    return profile


def _declared_key(tmp_path: Path) -> Dict[str, Any]:
    emits = inferred._namespace(tmp_path)["emits"]
    return dict(emits["plan_version"]["fidelity"]["columns"]["plan_id"])


class TestAWholeNumberKeyBesideItsMean:
    """The ids 1 to 1000, counted in bins that reach to 2001: the mean cuts the last one short."""

    EDGES = ["1", "101", "2001"]
    COUNTS = [185, 1665]

    def test_the_key_takes_its_published_bins_and_the_history_is_written(
        self, tmp_path: Path
    ) -> None:
        result = inferred._init(tmp_path, _keyed(self.EDGES, self.COUNTS, 500))
        assert [entry["emit"] for entry in inferred._entries(tmp_path)] == ["plan_version"]
        assert _declared_key(tmp_path)["bins"] == self.EDGES
        assert len(_declared_key(tmp_path)["binWeights"]) == 2
        said = _said(result)
        assert "hold fewer values than the history has entities" in said
        assert "its mean is not scored" in said

    def test_its_mean_is_read_and_not_scored(self, tmp_path: Path) -> None:
        result = inferred._init(tmp_path, _keyed(self.EDGES, self.COUNTS, 500))
        emit = inferred._namespace(tmp_path)["emits"]["plan_version"]
        assert not [
            item
            for item in emit["fidelity"]["properties"]
            if item["property"] == "mean" and item["column"] == "plan_id"
        ]
        mean = inferred._states(result)[f"{KEY}/1"]
        assert mean["state"] == "used"
        assert "not kept" in mean["note"]

    @pytest.mark.parametrize("by_file", [False, True])
    def test_nothing_still_says_that_its_bins_are_cut_to_the_mean(
        self, tmp_path: Path, by_file: bool
    ) -> None:
        profile = _keyed(self.EDGES, self.COUNTS, 500)
        if by_file:
            keyed = profile["tables"]["plan_version"]["columns"]["plan_id"]
            profile = declared._profile_for_status()
            profile["tables"]["plan_version"]["columns"]["plan_id"] = keyed
            declared._inputs(tmp_path, profile)
            result = declared._declared(tmp_path)
        else:
            result = inferred._init(tmp_path, profile)
        assumed = [
            item["assumption"]
            for expose in result.artifacts["exposes"]
            for item in expose.get("assumptions", ())
            if item["subject"] == "plan_id"
        ]
        held = assumed + [
            gap["reason"]
            for gap in result.artifacts["gaps"]
            if gap["pointer"].endswith("/plan_version/fidelity/columns/plan_id")
        ]
        assert SHAPED_REASON not in held

    def test_the_bundle_runs_and_verifies_with_a_value_for_each_entity(
        self, tmp_path: Path
    ) -> None:
        inferred._init(tmp_path, _keyed(self.EDGES, self.COUNTS, 500))
        applied_and_verified(tmp_path, scored=True)
        rows = emitted_rows(tmp_path, "plan_version", "plans.profile.json")
        assert len({row[1] for row in rows}) == 1000

    def test_a_key_whose_cut_bins_hold_its_entities_keeps_them(self, tmp_path: Path) -> None:
        result = inferred._init(tmp_path, _keyed(["1", "101", "20001"], self.COUNTS, 5000))
        assert len(inferred._entries(tmp_path)) == 1
        assert len(_declared_key(tmp_path)["bins"]) > 3
        assert "hold fewer values than the history has entities" not in _said(result)

    def test_a_key_no_bins_of_which_hold_its_entities_keeps_the_refusal(
        self, tmp_path: Path
    ) -> None:
        result = inferred._init(tmp_path, _keyed(["1", "101", "901"], self.COUNTS, 300))
        assert "history" not in inferred._namespace(tmp_path)
        assert "fewer than its 1000 entities" in _said(result)

    def test_a_history_file_over_such_a_key_is_written_too(self, tmp_path: Path) -> None:
        profile = declared._profile_for_status()
        keyed = _keyed(self.EDGES, self.COUNTS, 500)["tables"]["plan_version"]["columns"]
        profile["tables"]["plan_version"]["columns"]["plan_id"] = keyed["plan_id"]
        declared._inputs(tmp_path, profile)
        declared._declared(tmp_path)
        assert _declared_key(tmp_path)["bins"] == self.EDGES


class TestFirstStartsWithAnOpenEnd:
    """Fewer records than the least cell hold the earliest or the latest start, so neither is published."""

    def _init(self, tmp_path: Path, edges: List[str], counts: List[int], **options: Any) -> Any:
        profile = inferred._profile()
        profile["tables"]["plan_version"]["history"]["firstStart"] = inferred._bins(
            edges, counts, 1000
        )
        return inferred._init(tmp_path, profile, **options)

    def test_an_open_first_bin_is_cut_at_the_window_and_keeps_its_count(
        self, tmp_path: Path
    ) -> None:
        middle, last = inferred._ms(2025, 4, 1), inferred._ms(2025, 9, 1)
        result = self._init(tmp_path, [OPEN_LOW, middle, last], [600, 400])
        (entry,) = inferred._entries(tmp_path)
        assert entry["start"]["bins"] == ["2024-06-01", "2025-04-01", "2025-09-01"]
        assert [Fraction(text) for text in entry["start"]["binWeights"]] == [
            Fraction(3, 5),
            Fraction(2, 5),
        ]
        said = _said(result)
        assert "publishes no earliest first start" in said
        assert "is not known" in said

    def test_an_open_last_bin_is_cut_at_the_historys_until(self, tmp_path: Path) -> None:
        first, middle = inferred._ms(2025, 1, 1), inferred._ms(2025, 4, 1)
        result = self._init(tmp_path, [first, middle, OPEN_HIGH], [600, 400])
        (entry,) = inferred._entries(tmp_path)
        assert entry["start"]["bins"] == ["2025-01-01", "2025-04-01", entry["until"]]
        assert "publishes no latest first start" in _said(result)

    def test_the_run_keeps_the_count_of_the_open_bin(self, tmp_path: Path) -> None:
        middle, last = inferred._ms(2025, 4, 1), inferred._ms(2025, 9, 1)
        self._init(tmp_path, [OPEN_LOW, middle, last], [100, 900])
        applied_and_verified(tmp_path, scored=True)
        first: Dict[Any, str] = {}
        for row in emitted_rows(tmp_path, "plan_version", "plans.profile.json"):
            first[row[1]] = min(first.get(row[1], "9999"), row[3])
        early = sum(1 for start in first.values() if start < "2025-04-01")
        assert abs(early - 100) <= 30

    def test_an_open_bin_that_lies_outside_the_window_leaves_the_histogram_unused(
        self, tmp_path: Path
    ) -> None:
        old, last = inferred._ms(2020, 1, 1), inferred._ms(2025, 9, 1)
        result = self._init(tmp_path, [OPEN_LOW, old, last], [600, 400])
        (entry,) = inferred._entries(tmp_path)
        assert "start" not in entry
        said = _said(result)
        assert "histogram of first starts is not used" in said
        assert "outside [timeBounds.start, until]" in said

    def test_a_start_read_from_the_column_is_not_called_missing(self, tmp_path: Path) -> None:
        old, middle, last = (
            inferred._ms(2020, 1, 1),
            inferred._ms(2025, 4, 1),
            inferred._ms(2025, 9, 1),
        )
        profile = released._profile()
        outside = inferred._bins([old, middle, last], [600, 400], 1000)
        profile["tables"]["tier_version"]["history"]["firstStart"] = outside
        result = released._init(tmp_path, profile, released.ACTIVATED)
        assert "start" in released._entry(tmp_path)
        assert "writes no start" not in _said(result)

    def test_a_histogram_inside_the_window_says_nothing_of_an_open_end(
        self, tmp_path: Path
    ) -> None:
        profile = inferred._profile()
        result = inferred._init(tmp_path, profile)
        assert "first start" not in _said(result)


def _agreeing_on_350_ended(path: Path) -> None:
    """Have the tables of the profile at *path* agree: 350 of 1,000 entities ended, an event a version."""
    profile = json.loads(path.read_text(encoding="utf-8"))
    current, change = (profile["tables"][name] for name in ("plan_current", "plan_change"))
    current["columns"]["status"]["statistics"] = [
        inferred._levels(declared.STATUS, [650, 350], 1000)
    ]
    change["rowCount"] = 1850
    change["columns"]["op"]["statistics"] = [
        inferred._levels(["c", "d", "u"], [1000, 350, 500], 1850)
    ]
    path.write_text(json.dumps(profile), encoding="utf-8")


class TestAHistoryFileBesideGroupedCounts:
    """The profile counts ``status`` by ``tier``; the file tracks one and ends its entities on the other."""

    def _inputs(self, tmp_path: Path) -> None:
        profile = declared._profile_for_status()
        columns = profile["tables"]["plan_version"]["columns"]
        columns["status"]["statistics"].append(
            inferred._transitions(
                "tier",
                declared.STATUS,
                {"basic": [950, 50], "plus": [500, 100], "pro": [50, 200]},
            )
        )
        declared._inputs(tmp_path, profile)

    def test_the_pair_is_left_out_and_the_bundle_is_written(self, tmp_path: Path) -> None:
        self._inputs(tmp_path)
        result = declared._declared(tmp_path)
        emit = declared._namespace(tmp_path)["emits"]["plan_version"]["fidelity"]["columns"]
        assert "given" not in emit["status"] and "given" not in emit["tier"]
        entry = inferred._states(result)["/tables/plan_version/columns/status/statistics/1"]
        assert entry["state"] == "unused"
        assert "the history file tracks tier" in entry["note"]

    def _tier_by_status(self, tmp_path: Path) -> Dict[str, Any]:
        """The file ends its entities on ``status`` and tracks nothing; ``tier`` is counted by ``status``."""
        profile = declared._profile_for_status()
        profile["tables"]["plan_version"]["columns"]["tier"]["statistics"].append(
            inferred._transitions(
                "status", inferred.TIER, {"active": [900, 500, 100], "ended": [50, 100, 200]}
            )
        )
        declared._inputs(tmp_path, profile)
        document = copy.deepcopy(declared.HISTORY_FILE)
        del document["history"][0]["tracked"]
        return document

    def test_a_column_drawn_given_the_one_the_entities_end_on_keeps_its_pair(
        self, tmp_path: Path
    ) -> None:
        document = self._tier_by_status(tmp_path)
        declared._declared(tmp_path, document)
        emit = declared._namespace(tmp_path)["emits"]["plan_version"]["fidelity"]["columns"]
        assert emit["tier"]["given"] == "status"

    def test_only_the_pair_plan_refuses_is_left_out_of_a_chain(self, tmp_path: Path) -> None:
        # channel is the root, so status is drawn given it, and tier given status.
        document = self._tier_by_status(tmp_path)
        path = tmp_path / "plans.profile.json"
        profile = yaml.safe_load(path.read_text(encoding="utf-8"))
        profile["tables"]["plan_version"]["columns"]["status"]["statistics"].append(
            inferred._transitions(
                "channel", declared.STATUS, {"app": [1090, 10], "web": [410, 340]}
            )
        )
        path.write_text(json.dumps(profile), encoding="utf-8")
        result = declared._declared(tmp_path, document)
        emit = declared._namespace(tmp_path)["emits"]["plan_version"]["fidelity"]["columns"]
        assert "given" not in emit["status"] and emit["tier"]["given"] == "status"
        entry = inferred._states(result)["/tables/plan_version/columns/status/statistics/1"]
        assert entry["state"] == "unused"
        assert "the history file ends its entities on status" in entry["note"]

    def test_a_refusal_of_the_file_itself_is_the_one_reported(self, tmp_path: Path) -> None:
        self._inputs(tmp_path)
        document = copy.deepcopy(declared.HISTORY_FILE)
        del document["history"][0]["tracked"][0]["transitions"]["pro"]
        result = declared._init(tmp_path, declared._write(tmp_path, document))
        assert result.exit_code == 1
        assert "transitions has no row for the level 'pro'" in result.stderr

    def test_the_contracts_end_marker_takes_its_column_out_of_the_pair(
        self, tmp_path: Path
    ) -> None:
        document = self._tier_by_status(tmp_path)
        del document["history"][0]["end"]
        path = tmp_path / "plans.fluid.yml"
        contract = yaml.safe_load(path.read_text(encoding="utf-8"))
        for expose in contract["exposes"]:
            for entity in expose["semantics"]["entities"]:
                if expose["exposeId"] == "plan_version" and entity["type"] == "natural":
                    entity["lifecycle"] = {"endMarker": {"column": "status", "value": "ended"}}
        path.write_text(yaml.safe_dump(contract, sort_keys=False), encoding="utf-8")
        _agreeing_on_350_ended(tmp_path / "plans.profile.json")
        declared._declared(tmp_path, document)
        emit = declared._namespace(tmp_path)["emits"]["plan_version"]["fidelity"]["columns"]
        assert "given" not in emit["tier"]
        (entry,) = declared._namespace(tmp_path)["history"]
        assert (entry["end"]["column"], entry["end"]["value"]) == ("status", "ended")
        applied_and_verified(tmp_path, scored=True)

    def test_two_columns_the_file_does_not_set_keep_their_pair(self, tmp_path: Path) -> None:
        profile = declared._profile_for_status()
        columns = profile["tables"]["plan_version"]["columns"]
        columns["channel"]["statistics"].append(
            inferred._transitions(
                "tier",
                ["app", "web"],
                {"basic": [900, 100], "plus": [150, 450], "pro": [50, 200]},
            )
        )
        declared._inputs(tmp_path, profile)
        document = copy.deepcopy(declared.HISTORY_FILE)
        del document["history"][0]["tracked"]
        declared._declared(tmp_path, document)
        emit = declared._namespace(tmp_path)["emits"]["plan_version"]["fidelity"]["columns"]
        assert emit["tier"]["given"] == "channel"
