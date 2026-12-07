# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Each result schema's keys, held to the format version that ships them (RESULT-SPEC.md section 2).

``released_keys.json`` beside this file holds, for each released ``formatVersion``, the keys
every stage's schema names for a stage that succeeded: the envelope's and the artifacts', as
dotted paths, ``[]`` for the items of a list and ``*`` for the values of a map. The tests hold
the schemas in the package to it:

- a minor version only adds, so the schemas name every key of every released version of their
  major;
- a schema whose keys differ from the newest released version's is a new version, so
  ``FORMAT_VERSION`` is above that version, and a key added after a release raises the minor;
- RESULT-SPEC.md section 1 names, in its ``formatVersion`` row, every key added since the
  newest released version.

A release adds its ``FORMAT_VERSION`` to the file when the file does not hold it yet (see
docs/RELEASING.md). Running this file prints the entry to add.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Mapping, Set, Tuple

import pytest

from flux_engine.result_format import FORMAT_VERSION, SCHEMA_STAGES, result_schema

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parent
_PINS = _HERE / "released_keys.json"
_RESULT_SPEC = _HERE.parents[1] / "docs" / "spec" / "RESULT-SPEC.md"


def _version(text: str) -> Tuple[int, int]:
    major, minor = text.split(".")
    return int(major), int(minor)


def schema_keys(schema: Mapping[str, Any]) -> Set[str]:
    """Every key the ``succeeded`` shape of *schema* names, as a dotted path, ``$ref`` followed."""
    definitions: Mapping[str, Any] = schema["$defs"]
    found: Set[str] = set()

    def walk(node: Any, path: str, followed: FrozenSet[str]) -> None:
        if not isinstance(node, dict):
            return
        reference = node.get("$ref")
        if isinstance(reference, str) and reference.startswith("#/$defs/"):
            name = reference.rsplit("/", 1)[1]
            if name not in followed:
                walk(definitions[name], path, followed | {name})
        for key, child in node.get("properties", {}).items():
            found.add(path + key)
            walk(child, path + key + ".", followed)
        for keyword in ("allOf", "anyOf", "oneOf"):
            for child in node.get(keyword, []):
                walk(child, path, followed)
        walk(node.get("items"), path + "[].", followed)
        walk(node.get("additionalProperties"), path + "*.", followed)

    walk(definitions["succeeded"], "", frozenset())
    return found


def current_keys() -> Dict[str, List[str]]:
    """``{stage: sorted keys}`` for the schemas this package ships."""
    return {stage: sorted(schema_keys(result_schema(stage))) for stage in SCHEMA_STAGES}


def _released() -> Dict[str, Dict[str, List[str]]]:
    pins: Dict[str, Dict[str, List[str]]] = json.loads(_PINS.read_text(encoding="utf-8"))
    return pins


def _newest_released() -> str:
    major = _version(FORMAT_VERSION)[0]
    pinned = [version for version in _released() if _version(version)[0] == major]
    assert pinned, f"released_keys.json pins no version of format {major}"
    return max(pinned, key=_version)


def test_the_pins_cover_this_major_and_every_stage() -> None:
    released = _released()
    assert all(re.fullmatch(r"[1-9][0-9]*\.(0|[1-9][0-9]*)", version) for version in released)
    assert _newest_released()
    for version, stages in released.items():
        assert sorted(stages) == sorted(SCHEMA_STAGES), version


@pytest.mark.parametrize("stage", SCHEMA_STAGES)
def test_a_schema_keeps_every_key_of_every_released_version_of_its_major(stage: str) -> None:
    major = _version(FORMAT_VERSION)[0]
    now = set(current_keys()[stage])
    for version, stages in sorted(_released().items(), key=lambda item: _version(item[0])):
        if _version(version)[0] != major:
            continue
        gone = sorted(set(stages[stage]) - now)
        assert not gone, (
            f"{stage}: {gone} were in format {version}; removing a key is a major change "
            "(RESULT-SPEC.md section 2)"
        )


def test_a_change_of_keys_since_the_newest_release_raises_the_minor() -> None:
    newest = _newest_released()
    now = current_keys()
    if now == _released()[newest]:
        assert _version(FORMAT_VERSION) >= _version(newest)
        return
    added = {
        stage: sorted(set(keys) - set(_released()[newest][stage])) for stage, keys in now.items()
    }
    assert _version(FORMAT_VERSION) > _version(newest), (
        f"the schemas add {({s: a for s, a in added.items() if a})} to format {newest}, "
        f"so FORMAT_VERSION ({FORMAT_VERSION}) must be above it"
    )


def test_the_spec_names_every_key_added_since_the_newest_release() -> None:
    newest = _released()[_newest_released()]
    row = next(
        line
        for line in _RESULT_SPEC.read_text(encoding="utf-8").splitlines()
        if line.startswith("| `formatVersion` |")
    )
    assert f'`"{FORMAT_VERSION}"`' in row
    named = set(re.findall(r"`([^`]+)`", row))
    for stage, keys in current_keys().items():
        for key in sorted(set(keys) - set(newest[stage])):
            leaf = key.rsplit(".", 1)[-1]
            assert leaf in named, f"RESULT-SPEC.md section 1 does not name {stage}'s {key!r}"


if __name__ == "__main__":
    print(json.dumps({FORMAT_VERSION: current_keys()}, indent=2, sort_keys=True))
