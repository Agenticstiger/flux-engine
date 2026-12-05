# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A nullable whole-number foreign key into a table the profile releases whole, tracked by a history.

A column that may hold NULL and whose null count the profile does not publish declares a zero
``nullFraction``: no NULL is drawn. A tracked column may declare no ``nullFraction``, since a change
cannot be NULL (``FLX-3403``), so a history used to carry such a key, or plan refused the history
file that tracked it. A zero share draws no NULL, as no share does, so the history now tracks the
key over the catalogue's keys and the key declares none. A key whose profile counts NULL in it
still cannot be tracked: the history ``init`` infers carries it, and a history file that tracks it
is refused, saying why.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
import yaml

from flux_engine.cli._init import run_init

from .test_history_declared_catalogue import CONTRACT, PLANTS, _profile
from .test_history_init import _entries, _metrics, _namespace

pytestmark = pytest.mark.integration

KEYS = ["1", "2", "3", "4"]

#: ``CONTRACT`` whose plant key is a whole number that a lease may leave empty.
NULLABLE = CONTRACT.replace(
    "        - { name: plant_id, type: STRING, required: true }\n"
    "        - { name: common_name, type: STRING, required: true }\n",
    "        - { name: plant_id, type: INT, required: true }\n"
    "        - { name: common_name, type: STRING, required: true }\n",
).replace(
    "        - { name: plant_id, type: STRING, required: true }\n"
    "        - { name: valid_from, type: DATE, required: true }\n",
    "        - { name: plant_id, type: INT, required: false }\n"
    "        - { name: valid_from, type: DATE, required: true }\n",
)


def _numbered(nulls: Optional[int] = None) -> Dict[str, Any]:
    """The garden's release over whole-number plant keys; *nulls* is the leases' published null count."""
    text = json.dumps(_profile(rows=[[key, f"plant {key}"] for key in KEYS]))
    for name, key in zip(PLANTS, KEYS, strict=True):
        text = text.replace(f'"{name}"', f'"{key}"')
    profile: Dict[str, Any] = json.loads(text)
    if nulls is not None:
        counted = {**_metrics("1", "4", 1850)["count"], "definition": "nullCount/1", "value": nulls}
        profile["tables"]["lease"]["columns"]["plant_id"]["metrics"] = {"nullCount": counted}
    return profile


def _init(
    tmp_path: Path,
    profile: Dict[str, Any],
    history: Optional[Dict[str, Any]] = None,
    expect: int = 0,
) -> Any:
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "garden.fluid.yaml").write_text(NULLABLE, encoding="utf-8")
    (tmp_path / "garden.profile.json").write_text(json.dumps(profile), encoding="utf-8")
    more: Dict[str, str] = {}
    if history is not None:
        (tmp_path / "history.yml").write_text(yaml.safe_dump(history), encoding="utf-8")
        more["history"] = str(tmp_path / "history.yml")
    result = run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "garden.fluid.yaml"),
        profile=str(tmp_path / "garden.profile.json"),
        **more,
    )
    assert result.exit_code == expect, result.stderr
    return result


def _tracked(tmp_path: Path) -> List[str]:
    (entry,) = _entries(tmp_path)
    return [item["column"] for item in entry.get("tracked", [])]


def _plant(tmp_path: Path) -> Dict[str, Any]:
    """The lease's plant key as the bundle declares it."""
    found: Dict[str, Any] = _namespace(tmp_path)["emits"]["lease"]["fidelity"]["columns"][
        "plant_id"
    ]
    return found


def test_an_inferred_history_tracks_a_nullable_key_over_the_catalogue(tmp_path: Path) -> None:
    _init(tmp_path, _numbered())
    assert _tracked(tmp_path) == ["plant_id"]
    plant = _plant(tmp_path)
    assert "nullFraction" not in plant and list(plant["levels"]) == KEYS, plant


def test_a_declared_history_tracks_a_nullable_key_over_the_catalogue(tmp_path: Path) -> None:
    _init(tmp_path / "inferred", _numbered())
    (entry,) = _entries(tmp_path / "inferred")
    _init(tmp_path / "declared", _numbered(), {"history": [copy.deepcopy(entry)]})
    assert _tracked(tmp_path / "declared") == ["plant_id"]
    assert "nullFraction" not in _plant(tmp_path / "declared")


def test_an_inferred_history_carries_a_key_whose_nulls_are_counted(tmp_path: Path) -> None:
    result = _init(tmp_path, _numbered(nulls=90))
    assert _tracked(tmp_path) == []
    assert "a change cannot be NULL" in result.stdout, result.stdout


def test_a_history_file_that_tracks_a_key_whose_nulls_are_counted_is_refused(
    tmp_path: Path,
) -> None:
    _init(tmp_path / "inferred", _numbered())
    (entry,) = _entries(tmp_path / "inferred")
    result = _init(
        tmp_path / "declared", _numbered(nulls=90), {"history": [copy.deepcopy(entry)]}, expect=1
    )
    message = result.stderr
    assert "tracks 'plant_id'" in message and "declares a nullFraction" in message, message
    assert "90" not in message


def _unused(stdout: str) -> str:
    """The lines ``init`` prints of the statistics no number rests on."""
    return (
        stdout.split("unused (", 1)[-1].split("parameters:", 1)[0] if "unused (" in stdout else ""
    )


def test_a_published_count_of_no_null_is_still_read(tmp_path: Path) -> None:
    result = _init(tmp_path, _numbered(nulls=0))
    assert _tracked(tmp_path) == ["plant_id"]
    assert "nullFraction" not in _plant(tmp_path)
    assert "/columns/plant_id/metrics/nullCount" not in _unused(result.stdout), result.stdout


def test_the_assumption_that_no_null_is_drawn_still_stands(tmp_path: Path) -> None:
    result = _init(tmp_path, _numbered())
    assert _tracked(tmp_path) == ["plant_id"]
    said = [line for line in result.stdout.splitlines() if "no nulls are drawn" in line]
    assert any("plant_id" in line for line in said), result.stdout
