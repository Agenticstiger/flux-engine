# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` writes the history of a table as an exact profile publishes it.

An exact profile withholds the ends of a column that few records hold, publishes a mean beside each
number column's histogram, and counts pairs of categorical columns. Pinned here, through
``run_init``, the plan and the run (ADR 0017, amendment of 2026-12-24):

* a whole-number key whose bins, cut to its published mean, hold fewer values than the history has
  entities takes the published bins back, and its mean is not scored;
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.author.columns import SHAPED_REASON

from . import test_history_init as inferred
from . import test_init_history_file as declared
from ._written import applied_and_verified, emitted_rows
from .test_history_int_key_bins import _binned

pytestmark = pytest.mark.integration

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
