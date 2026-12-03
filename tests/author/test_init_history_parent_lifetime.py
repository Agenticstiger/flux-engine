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
from typing import Any, Dict, List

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


def _histogram(counts: List[int]) -> Dict[str, Any]:
    edges = [_ms(2025, month, 1) for month in range(1, len(counts) + 2)]
    return {
        "definition": "marginalHistogram/1",
        "sampleSize": {"min": 900, "max": 1100},
        "disclosure": "none",
        "bins": edges,
        "groups": [
            {"group": "", "k": sum(counts), "status": "F", "binCounts": counts},
        ],
    }


def _pair() -> Dict[str, Any]:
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
                "bins": ["1800", "2500", "3000"],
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


def test_a_parent_that_leaves_an_entity_no_room_is_not_a_bound(tmp_path: Path) -> None:
    # The leave dates are drawn over the whole window, so some members leave before their
    # memberships could begin: the plan would refuse the bound, so the history is written without it.
    result = _written(
        tmp_path, _library_profile(lives=True, long_lives=False), _library(lives=True)
    )
    said = {item["subject"]: item["assumption"] for item in result.artifacts["notes"]}
    assert any(
        "history parent member" in subject and "no parent.lifetime is written" in text
        for subject, text in said.items()
    ), said
    block = _block(tmp_path)
    assert [item["emit"] for item in block["lifetimes"]] == ["member"]
    (history,) = block["history"]
    assert history["parent"] == {"relationship": "member"}
