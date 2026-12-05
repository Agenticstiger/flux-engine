# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A grouped-by-link histogram of a history's natural entity: the history keeps the column a key.

A history lays its natural entity out as one value per entity, a key over the entities, and the
generator refuses a key drawn from weights given another column, since such a draw repeats values
(``FLX-3403``). A private release can still publish a histogram of that column grouped by a column
of its linked row, such as the leases' numbers by the gardener's zone. ``init`` passes it over,
with the reason, and writes the history it reads, where it used to refuse its own bundle.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.cli._init import run_init

from ._written import emitted_rows
from .test_history_declared_catalogue import CONTRACT, LINK, _profile
from .test_history_init import _bins, _entries, _levels

pytestmark = pytest.mark.integration

ZONES = ["east", "west"]
EDGES = ["1", "251", "501", "751", "1001"]

#: ``CONTRACT`` whose gardeners are each in a zone.
ZONED = CONTRACT.replace(
    "        - { name: gardener_id, type: INT, required: true }\n    semantics:\n"
    "      entities:\n        - { name: gardener, type: primary, expr: gardener_id }\n",
    "        - { name: gardener_id, type: INT, required: true }\n"
    "        - { name: zone, type: STRING, required: true }\n    semantics:\n"
    "      entities:\n        - { name: gardener, type: primary, expr: gardener_id }\n",
)


def _zoned(linked: bool = True) -> Dict[str, Any]:
    """The garden's release, its gardeners zoned, and the lease numbers' histogram by zone."""
    assert ZONED != CONTRACT
    profile = _profile()
    gardener = profile["tables"]["gardener"]["columns"]
    gardener["zone"] = {"domain": "category", "statistics": [_levels(ZONES, [600, 400], 1000)]}
    if linked:
        by_zone = _bins(EDGES, [0, 0, 0, 0], 1)
        by_zone["groupByLink"] = {
            "parent": LINK["parent"],
            "columns": LINK["child"]["columns"],
            "column": "zone",
        }
        by_zone["groups"] = [
            {"group": "east", "k": 1110, "binCounts": [300, 280, 270, 260], "status": "F"},
            {"group": "west", "k": 740, "binCounts": [170, 190, 180, 200], "status": "F"},
        ]
        own = _bins(EDGES, [470, 470, 450, 460], 1850)
        profile["tables"]["lease"]["columns"]["lease_no"]["statistics"] = [own, by_zone]
    return profile


def _init(tmp_path: Path, profile: Dict[str, Any]) -> Any:
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "garden.fluid.yaml").write_text(ZONED, encoding="utf-8")
    (tmp_path / "garden.profile.json").write_text(json.dumps(profile), encoding="utf-8")
    result = run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "garden.fluid.yaml"),
        profile=str(tmp_path / "garden.profile.json"),
    )
    assert result.exit_code == 0, result.stderr
    return result


def _tracked(tmp_path: Path) -> List[str]:
    (entry,) = _entries(tmp_path)
    return [item["column"] for item in entry["tracked"]]


def test_init_writes_the_history_when_its_entity_is_grouped_by_a_link(tmp_path: Path) -> None:
    _init(tmp_path, _zoned())
    assert _tracked(tmp_path) == ["plant_id"]


def test_init_says_why_it_passes_the_grouping_over(tmp_path: Path) -> None:
    result = _init(tmp_path, _zoned())
    assert "lease_no" in result.stdout and "natural entity" in result.stdout, result.stdout


def test_a_run_gives_every_lease_one_number(tmp_path: Path) -> None:
    _init(tmp_path, _zoned())
    leases = emitted_rows(tmp_path, "lease", "garden.profile.json", verify=True)
    by_number: Dict[int, set] = {}
    for row in leases:
        by_number.setdefault(row[1], set()).add(row[2])
    assert by_number and all(len(holders) == 1 for holders in by_number.values())


def test_the_same_release_without_the_grouping_writes_the_same_history(tmp_path: Path) -> None:
    _init(tmp_path / "with", _zoned())
    _init(tmp_path / "without", _zoned(linked=False))
    assert _entries(tmp_path / "with") == _entries(tmp_path / "without")
