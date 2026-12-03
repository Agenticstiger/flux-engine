# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` keeps a written history inside the lifetime of its parent.

A library's memberships are versions of one membership per member. When the bundle declares a
``lifetimes`` entry for the members (a join date and a leave date), each membership entity is kept
between the two dates of its member (KERNEL-SPEC-2, "The parent bound"): the history's ``parent``
holds ``lifetime: true``. A parent with no ``lifetimes`` entry gets no such key, so a bundle whose
parents have no lifetime keeps its bytes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest
import yaml

from flux_engine.stages.plan import plan

from .test_history_init import CONTRACT, _ms, _profile
from .test_history_init import _init as _written

pytestmark = pytest.mark.integration

NAMESPACE = "com.agentics.flux/1"

#: The contract of ``plans.fluid.yml`` with the account renamed a member, who joins and may leave.
_MEMBER_DATES = """\
        - { name: member_id, type: INT, required: true }
        - { name: joined_on, type: DATE, required: true }
        - { name: left_on, type: DATE }
      invariants:
        - id: member_left_after_joined
          check: "left_on IS NULL OR left_on >= joined_on"
          mustBeLessOrEqualTo: 5
          unit: percent
"""


def _library(*, lives: bool) -> str:
    text = CONTRACT.read_text(encoding="utf-8").replace("account", "member")
    if lives:
        text = text.replace(
            "        - { name: member_id, type: INT, required: true }\n", _MEMBER_DATES, 1
        )
    return text


def _histogram(counts: List[int], first: Tuple[int, int] = (2025, 1)) -> Dict[str, Any]:
    months = [first[1] - 1 + step for step in range(len(counts) + 1)]
    edges = [_ms(first[0] + month // 12, month % 12 + 1, 1) for month in months]
    return {
        "definition": "marginalHistogram/1",
        "sampleSize": {"min": 900, "max": 1100},
        "disclosure": "none",
        "bins": edges,
        "groups": [
            {"group": "", "k": sum(counts), "status": "F", "binCounts": counts},
        ],
    }


def _pair(bins: Tuple[str, str, str] = ("1800", "2500", "3000")) -> Dict[str, Any]:
    """Members leave between five and eight years after they join, and never before."""
    sample = {"min": 900, "max": 1100}
    return {
        "start": "joined_on",
        "end": "left_on",
        "order": {
            "definition": "levelHistogram/1",
            "levels": ["after", "before", "same"],
            "sampleSize": sample,
            "disclosure": "none",
            "groups": [{"group": "", "k": 1000, "levelCounts": [1000, 0, 0], "status": "F"}],
        },
        "statistics": [
            {
                "definition": "marginalHistogram/1",
                "bins": list(bins),
                "sampleSize": sample,
                "disclosure": "none",
                "groups": [{"group": "", "k": 1000, "binCounts": [500, 500], "status": "F"}],
            }
        ],
    }


def _library_profile(*, lives: bool, long_lives: bool = True) -> Dict[str, Any]:
    profile = json.loads(json.dumps(_profile()).replace("account", "member"))
    profile["disclosureRules"]["none"] = {}
    if lives:
        columns = profile["tables"]["member"]["columns"]
        columns["joined_on"] = {
            "domain": "timestamp",
            "statistics": [_histogram([300, 500, 200, 0, 0])],
        }
        if long_lives:
            profile["tables"]["member"]["datePairs"] = [_pair()]
        columns["left_on"] = {
            "domain": "timestamp",
            "statistics": [_histogram([300, 500, 200, 0, 0])],
        }
    return profile


def _block(tmp_path: Path) -> Dict[str, Any]:
    text = (tmp_path / "bundle" / "simulation.flux.yml").read_text(encoding="utf-8")
    block: Dict[str, Any] = yaml.safe_load(text)["extensions"][NAMESPACE]
    return block


def test_a_history_is_kept_inside_the_lifetime_of_its_parent(tmp_path: Path) -> None:
    _written(tmp_path, _library_profile(lives=True), _library(lives=True))
    block = _block(tmp_path)
    assert [item["emit"] for item in block["lifetimes"]] == ["member"]
    (history,) = block["history"]
    assert history["parent"]["relationship"] == "member"
    assert history["parent"]["lifetime"] is True
    planned = plan(
        tmp_path / "bundle",
        state_dir=tmp_path / "state",
        profile=tmp_path / "plans.profile.json",
        stage=False,
    )
    assert planned.success, planned.stderr


def test_a_parent_with_no_lifetime_leaves_the_history_parent_as_it_was(tmp_path: Path) -> None:
    _written(tmp_path, _library_profile(lives=False), _library(lives=False))
    block = _block(tmp_path)
    assert "lifetimes" not in block
    (history,) = block["history"]
    assert history["parent"] == {"relationship": "member"}


def _no_key_noted(result: Any) -> bool:
    said = {item["subject"]: item["assumption"] for item in result.artifacts["notes"]}
    return any(
        "history parent member" in subject
        and "could leave an entity no room for a version" in text
        and "no parent.lifetime is written" in text
        for subject, text in said.items()
    )


def test_a_parent_that_may_leave_an_entity_no_room_is_not_a_bound(tmp_path: Path) -> None:
    # The leave dates are drawn over the whole window, so some members could leave before their
    # memberships begin: the declared numbers do not prove the room, so no key is written. The
    # decision is made from the declarations.
    result = _written(
        tmp_path, _library_profile(lives=True, long_lives=False), _library(lives=True)
    )
    assert _no_key_noted(result), result.artifacts["notes"]
    block = _block(tmp_path)
    assert [item["emit"] for item in block["lifetimes"]] == ["member"]
    (history,) = block["history"]
    assert history["parent"] == {"relationship": "member"}


def test_parents_that_may_start_in_the_last_day_of_the_window_are_not_a_bound(
    tmp_path: Path,
) -> None:
    profile = _library_profile(lives=True)
    columns = profile["tables"]["member"]["columns"]
    columns["joined_on"]["statistics"] = [_histogram([300, 500, 200, 0, 0, 0, 0, 0, 50])]
    result = _written(tmp_path, profile, _library(lives=True))
    assert _no_key_noted(result), result.artifacts["notes"]
    (history,) = _block(tmp_path)["history"]
    assert history["parent"] == {"relationship": "member"}


def test_the_bound_holds_at_a_larger_scale(tmp_path: Path) -> None:
    _written(tmp_path, _library_profile(lives=True), _library(lives=True))
    planned = plan(
        tmp_path / "bundle",
        state_dir=tmp_path / "state",
        profile=tmp_path / "plans.profile.json",
        stage=False,
        scale=2,
    )
    assert planned.success, planned.stderr


def test_a_range_on_the_validity_columns_that_ends_before_the_parents_start_is_not_a_bound(
    tmp_path: Path,
) -> None:
    # valid_from ranges to 2025-09-01, so a version starts by 2025-09-02 at the latest, and a
    # parent that may start on 2025-09-01 leaves an entity no room, whatever until says.
    profile = _library_profile(lives=True)
    columns = profile["tables"]["member"]["columns"]
    columns["joined_on"]["statistics"] = [_histogram([300, 500, 200, 0, 0, 0, 0, 50])]
    result = _written(tmp_path, profile, _library(lives=True))
    assert _no_key_noted(result), result.artifacts["notes"]
    (history,) = _block(tmp_path)["history"]
    assert history["parent"] == {"relationship": "member"}


def test_a_range_on_the_validity_columns_that_starts_after_the_parents_do_is_not_a_bound(
    tmp_path: Path,
) -> None:
    # Members join from 2024-07 and live 20 to 60 days; no version can start before the validity
    # range's low end (2025-01-01), by when a short-lived member has gone.
    profile = _library_profile(lives=True)
    columns = profile["tables"]["member"]["columns"]
    early = _histogram([300, 500, 200], (2024, 7))
    columns["joined_on"]["statistics"] = [early]
    columns["left_on"]["statistics"] = [early]
    profile["tables"]["member"]["datePairs"] = [_pair(("20", "40", "60"))]
    result = _written(tmp_path, profile, _library(lives=True))
    assert _no_key_noted(result), result.artifacts["notes"]
    (history,) = _block(tmp_path)["history"]
    assert history["parent"] == {"relationship": "member"}


def test_a_parent_that_is_itself_a_period_is_not_a_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A period's end is cut at its parent's end, so it can equal its start: no room is proved.
    from flux_engine.author import bundle

    original = bundle._keep_within_parent_lives

    def with_a_period(planned: Any, histories: Any, dated: Any, *rest: Any) -> None:
        period = {"emit": "member", "relationship": "household", "lifetime": True}
        dated.within.append(period)
        try:
            original(planned, histories, dated, *rest)
        finally:
            dated.within.remove(period)

    monkeypatch.setattr(bundle, "_keep_within_parent_lives", with_a_period)
    result = _written(tmp_path, _library_profile(lives=True), _library(lives=True))
    assert _no_key_noted(result), result.artifacts["notes"]
