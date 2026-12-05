# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init --history`` tracks a foreign key into a table a private release publishes whole.

A garden's leases move between plants, and the plants are a public catalogue that the release
publishes whole in its ``references`` section. A history file that tracks the lease's plant key
gets the catalogue's keys as the column's levels, as the history ``init`` infers does (ADR 0017
section 13), so the bundle validates and every plant key a run writes is a catalogue key.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
import yaml

from flux_engine.cli._init import run_init

from ._written import emitted_rows
from .test_history_init import _bins, _entries, _levels, _metrics, _ms, _namespace, _transitions

pytestmark = pytest.mark.integration

PLANTS = ["P01", "P02", "P03", "P04"]
SCHEMA_URL_1_6_0 = "https://agenticstiger.github.io/flux/engine/spec/profile/1-6-0/FluxProfile.json"

CONTRACT = """\
fluidVersion: "0.7.7"
kind: DataProduct
id: garden.leases
name: Garden leases
metadata:
  owner:
    team: garden-team
exposes:
  - exposeId: gardener
    kind: table
    binding:
      platform: local
      format: parquet
      location: { path: ./out/gardener.parquet }
    contract:
      schema:
        - { name: gardener_id, type: INT, required: true }
    semantics:
      entities:
        - { name: gardener, type: primary, expr: gardener_id }
  - exposeId: plant
    kind: table
    policy: { classification: Public }
    binding:
      platform: local
      format: parquet
      location: { path: ./out/plant.parquet }
    contract:
      schema:
        - { name: plant_id, type: STRING, required: true }
        - { name: common_name, type: STRING, required: true }
    semantics:
      entities:
        - { name: plant, type: primary, expr: plant_id }
  - exposeId: lease
    kind: table
    binding:
      platform: local
      format: parquet
      location: { path: ./out/lease.parquet }
    contract:
      schema:
        - { name: lease_id, type: INT, required: true }
        - { name: lease_no, type: INT, required: true }
        - { name: gardener_id, type: INT, required: true }
        - { name: plant_id, type: STRING, required: true }
        - { name: valid_from, type: DATE, required: true }
        - { name: valid_to, type: DATE, required: false }
    semantics:
      entities:
        - { name: lease, type: primary, expr: lease_id }
        - { name: lease_no, type: natural, expr: lease_no }
      dimensions:
        - { name: valid_from, type: time, typeParams: { validityParams: { isStart: true } } }
        - { name: valid_to, type: time, typeParams: { validityParams: { isEnd: true } } }
      relationships:
        - name: held_by
          to: gardener
          fromColumns: [gardener_id]
          toColumns: [gardener_id]
          cardinality: many_to_one
        - name: grows
          to: plant
          fromColumns: [plant_id]
          toColumns: [plant_id]
          cardinality: many_to_one
"""

LINK = {
    "parent": {"table": "gardener", "columns": ["gardener_id"]},
    "child": {"table": "lease", "columns": ["gardener_id"]},
}


def _noisy(statistic: Dict[str, Any]) -> Dict[str, Any]:
    """*statistic* as a private release states it: each count a noisy value, with its noise."""
    found = copy.deepcopy(statistic)
    for group in found["groups"]:
        counts = group.pop("levelCounts" if "levelCounts" in group else "binCounts")
        group.pop("k", None)
        group["noisyCounts"] = [f"{count}.4" for count in counts]
    found["disclosure"] = "noisy"
    found["noise"] = {"mechanism": "gaussian", "scale": "8", "privacyLoss": {"rho": "0.125"}}
    return found


def _profile(rows: Optional[List[List[str]]] = None) -> Dict[str, Any]:
    """The garden's private release: the leases' history noisy, the plant catalogue published whole."""
    history = {
        "entity": ["lease_no"],
        "start": "valid_from",
        "end": "valid_to",
        "versionsPerEntity": _bins(["1", "2", "3", "4"], [400, 350, 250], 1000),
        "firstStart": _bins(
            [_ms(2025, 1, 1), _ms(2025, 4, 1), _ms(2025, 7, 1), _ms(2025, 9, 1)],
            [420, 330, 250],
            1000,
        ),
        "versionLength": _bins(["1", "30", "90", "365"], [250, 350, 250], 850),
        "chain": _levels(["dayBefore", "gap", "nextStart", "overlap"], [20, 10, 800, 20], 850),
        "lastVersion": _levels(["closed", "open"], [150, 850], 1000),
        "columns": {
            "plant_id": {
                "initial": _levels(PLANTS, [400, 300, 200, 100], 1000),
                "transitions": _transitions(
                    "plant_id",
                    PLANTS,
                    {
                        "P01": [0, 120, 60, 20],
                        "P02": [80, 0, 100, 40],
                        "P03": [50, 90, 0, 60],
                        "P04": [30, 40, 70, 0],
                    },
                ),
            }
        },
    }
    for key in ("versionsPerEntity", "firstStart", "versionLength", "chain", "lastVersion"):
        history[key] = _noisy(history[key])
    for column in history["columns"].values():
        for key in ("initial", "transitions"):
            column[key] = _noisy(column[key])
    return {
        "_producer": "https://example.invalid/profiler",
        "_schemaURL": SCHEMA_URL_1_6_0,
        "encoding": {"fractionalBits": 16, "rounding": "floor"},
        "disclosureRules": {
            "acro-default": {
                "dominance": {"k": "0.90", "n": 2},
                "minimumCell": 10,
                "pRatio": "0.10",
                "roundingBase": 5,
                "zerosDisclosive": True,
            },
            "noisy": {},
            "none": {},
        },
        "privacy": {
            "measure": "zeroConcentratedDP",
            "privacyLoss": {"rho": "1"},
            "privacyUnit": {"expose": "gardener", "follows": [{**LINK, "maxChildren": 4}]},
            "publicStructure": True,
            "records": "allotments/2025",
            "covers": "full",
        },
        "tables": {
            "gardener": {
                "rowCount": 1000,
                "columns": {
                    "gardener_id": {"domain": "number", "metrics": _metrics("1", "1000", 1000)}
                },
            },
            "lease": {
                "rowCount": 1850,
                "columns": {
                    "lease_id": {"domain": "number", "metrics": _metrics("1", "1850", 1850)},
                    "lease_no": {"domain": "number", "metrics": _metrics("1", "1000", 1850)},
                    "gardener_id": {"domain": "number", "metrics": _metrics("1", "1000", 1850)},
                    "plant_id": {"domain": "category"},
                    "valid_from": {
                        "domain": "timestamp",
                        "metrics": _metrics(_ms(2025, 1, 1), _ms(2025, 9, 1), 1850),
                    },
                    "valid_to": {
                        "domain": "timestamp",
                        "metrics": _metrics(_ms(2025, 2, 1), _ms(2025, 10, 1), 1850),
                    },
                },
                "history": history,
            },
        },
        "relationships": [{**LINK, "statistics": []}],
        "references": {
            "plant": {
                "disclosure": "none",
                "columns": ["plant_id", "common_name"],
                "rows": rows if rows is not None else [[key, f"plant {key}"] for key in PLANTS],
            }
        },
    }


def _write(directory: Path, profile: Dict[str, Any]) -> Dict[str, str]:
    """Write the contract and *profile* into *directory*; the paths ``run_init`` takes."""
    directory.mkdir(exist_ok=True)
    (directory / "garden.fluid.yaml").write_text(CONTRACT, encoding="utf-8")
    (directory / "garden.profile.json").write_text(json.dumps(profile), encoding="utf-8")
    return {
        "contract": str(directory / "garden.fluid.yaml"),
        "profile": str(directory / "garden.profile.json"),
    }


def _inferred(tmp_path: Path) -> Dict[str, Any]:
    """The history ``init`` infers from the garden's release, written as a history file."""
    result = run_init(
        str(tmp_path / "inferred" / "bundle"), **_write(tmp_path / "inferred", _profile())
    )
    assert result.exit_code == 0, result.stderr
    (entry,) = _entries(tmp_path / "inferred")
    assert [item["column"] for item in entry["tracked"]] == ["plant_id"]
    return {"history": [entry]}


def _init(tmp_path: Path, profile: Dict[str, Any], history: Dict[str, Any], expect: int = 0) -> Any:
    (tmp_path / "history.yml").write_text(yaml.safe_dump(history), encoding="utf-8")
    result = run_init(
        str(tmp_path / "bundle"), history=str(tmp_path / "history.yml"), **_write(tmp_path, profile)
    )
    assert result.exit_code == expect, result.stderr
    return result


def _plant_levels(tmp_path: Path) -> Dict[str, str]:
    """The levels the bundle declares for the lease's plant key."""
    levels: Dict[str, str] = _namespace(tmp_path)["emits"]["lease"]["fidelity"]["columns"][
        "plant_id"
    ]["levels"]
    return levels


def test_a_declared_history_tracks_a_key_into_the_published_catalogue(tmp_path: Path) -> None:
    history = _inferred(tmp_path)
    _init(tmp_path, _profile(), history)
    assert _plant_levels(tmp_path) == {key: "0.25" for key in PLANTS}
    assert _entries(tmp_path) == history["history"]


def test_every_plant_a_run_writes_is_a_catalogue_key(tmp_path: Path) -> None:
    _init(tmp_path, _profile(), _inferred(tmp_path))
    leases = emitted_rows(tmp_path, "lease", "garden.profile.json", verify=True)
    assert leases and {row[3] for row in leases} <= set(PLANTS)
    by_lease: Dict[int, List[str]] = {}
    for row in sorted(leases, key=lambda row: (row[1], row[4])):
        by_lease.setdefault(row[1], []).append(row[3])
    assert any(len(set(plants)) > 1 for plants in by_lease.values()), "some lease moves"


def test_init_says_why_the_column_takes_the_catalogues_keys(tmp_path: Path) -> None:
    result = _init(tmp_path, _profile(), _inferred(tmp_path))
    assert "declares plant's 4 keys as its levels, at equal weights" in result.stdout


def test_a_declared_level_that_is_no_catalogue_key_is_refused(tmp_path: Path) -> None:
    history = _inferred(tmp_path)
    history["history"][0]["tracked"][0]["initial"]["levels"][-1] = "P09"
    result = _init(tmp_path, _profile(), history, expect=1)
    assert "FLX-3403" in result.stderr
    assert "'P09'" in result.stderr


def test_a_catalogue_not_published_whole_declares_no_levels(tmp_path: Path) -> None:
    rows: List[List[Any]] = [[key, f"plant {key}"] for key in PLANTS] + [[None, "unnamed"]]
    result = _init(tmp_path, _profile(rows), _inferred(tmp_path), expect=1)
    assert "'plant_id', which is not categorical: it declares no levels" in result.stderr


def test_a_column_with_its_own_levels_keeps_them(tmp_path: Path) -> None:
    profile = _profile()
    profile["tables"]["lease"]["columns"]["plant_id"]["statistics"] = [
        _levels(PLANTS, [700, 500, 400, 250], 1850)
    ]
    _init(tmp_path, profile, _inferred(tmp_path))
    levels = _plant_levels(tmp_path)
    assert list(levels) == PLANTS
    assert len(set(levels.values())) > 1, "the profile's own weights, not equal ones"


def test_a_history_that_takes_no_key_leaves_the_other_columns_as_they_were(
    tmp_path: Path,
) -> None:
    profile = _profile()
    profile["tables"]["lease"]["columns"]["plant_id"]["statistics"] = [
        _levels(PLANTS, [700, 500, 400, 250], 1850)
    ]
    result = _init(tmp_path, profile, _inferred(tmp_path))
    gaps = [gap["pointer"] for gap in result.artifacts["gaps"]]
    assert any(pointer.endswith("/emits/lease/fidelity/columns/gardener_id") for pointer in gaps)


def test_levels_that_are_not_all_keys_give_way_to_the_catalogues_keys(tmp_path: Path) -> None:
    profile = _profile()
    profile["tables"]["lease"]["columns"]["plant_id"]["statistics"] = [
        _levels(["P01", "P02", "P03", "P09"], [700, 500, 400, 250], 1850)
    ]
    _init(tmp_path, profile, _inferred(tmp_path))
    assert _plant_levels(tmp_path) == {key: "0.25" for key in PLANTS}
