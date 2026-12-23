# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A visit's mood grouped by a column of its pass: drawn given it only where every version holds the same.

A pass has several versions, and a visit names the pass. A dependency sets the versions' grade. From
the tier, which the history tracks, the grade differs between the versions of a pass, and a draw given
it would read the version the key picked, so ``init`` passes the statistic over, says why, and keeps
the history and the mood's own draw. From the member, whom every version of a pass holds, it is drawn.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.author import bundle as author

from .test_history_date_pairs import (
    BY_PASS,
    _block,
    _by_pass,
    _init,
    _planned,
    _reasons,
    count_passes,
)
from .test_history_init import _levels

pytestmark = pytest.mark.integration

GRADES, MOODS = ["high", "low"], ["fine", "flat"]


def _contract(source: str) -> str:
    """``BY_PASS`` with a grade on the versions, which a dependency sets from *source*, and a visit's mood."""
    graded = BY_PASS.replace(
        "        - { name: renewed_on, type: DATE, required: false }\n",
        "        - { name: renewed_on, type: DATE, required: false }\n"
        "        - { name: grade, type: STRING, required: true }\n"
        "      invariants:\n"
        f"        - {{ id: graded, dependency: {{ from: [{source}], to: [grade] }} }}\n",
    ).replace(
        "        - { name: visited_on, type: DATE, required: false }\n",
        "        - { name: visited_on, type: DATE, required: false }\n"
        "        - { name: mood, type: STRING, required: true }\n",
    )
    assert "graded" in graded and "mood" in graded
    return graded


def _profile() -> Dict[str, Any]:
    found = _by_pass()
    versions = found["tables"]["tier_version"]["columns"]
    versions["grade"] = {"domain": "category", "statistics": [_levels(GRADES, [900, 950], 1850)]}
    by_grade = _levels(MOODS, [0, 0], 1)
    by_grade["groupByLink"] = {
        "parent": {"table": "tier_version", "columns": ["pass_id"]},
        "columns": ["pass_id"],
        "column": "grade",
    }
    by_grade["groups"] = [
        {"group": "high", "k": 1500, "levelCounts": [1200, 300], "status": "F"},
        {"group": "low", "k": 1500, "levelCounts": [300, 1200], "status": "F"},
    ]
    found["tables"]["visit"]["columns"]["mood"] = {
        "domain": "category",
        "statistics": [_levels(MOODS, [1500, 1500], 3000), by_grade],
    }
    return found


@pytest.mark.parametrize(("source", "drawn"), [("tier", False), ("member_id", True)])
def test_a_mood_is_drawn_given_a_grade_that_every_version_of_the_pass_holds(
    tmp_path: Path, source: str, drawn: bool
) -> None:
    result = _init(tmp_path, _profile(), _contract(source))
    assert result.exit_code == 0, result.stderr
    block = _block(tmp_path)
    assert [entry["emit"] for entry in block["history"]] == ["tier_version"]
    mood = block["emits"]["visit"]["fidelity"]["columns"]["mood"]
    reasons = _reasons(tmp_path, "/tables/visit/columns/mood/statistics/1")
    if drawn:
        assert mood["given"] == "tier.grade" and not reasons
    else:
        assert "given" not in mood and mood["levels"]
        assert reasons and all("no draw given it says which version" in item for item in reasons)
    _planned(tmp_path)


def test_a_draw_written_after_it_was_left_out_ends_in_the_plans_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the leaving-out switched off, every pass writes the same bundle, and ``init`` stops at the second."""
    link = author.link_givens

    def written_all_the_same(*args: Any, **options: Any) -> None:
        link(*args, **{**options, "ungiven": {}})

    monkeypatch.setattr(author, "link_givens", written_all_the_same)
    passes = count_passes(monkeypatch)
    result = _init(tmp_path, _profile(), _contract("tier"))
    assert result.exit_code == 1 and len(passes) == 2
    assert "FLX-3402" in result.stderr and "'mood' is drawn given tier.grade" in result.stderr
    assert not (tmp_path / "bundle").exists()
