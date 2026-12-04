# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A history file may give the lifetimes of the emits it names, and ``init`` writes the bundle against them.

A library's members join and may leave; their memberships are versions held inside the member's
lifetime. Pinned here, through ``run_init`` and ``plan``:

* a ``lifetimes`` entry in the file is the bundle's lifetime for its emit, in place of the one
  ``init`` would write, and a history in the same file whose parent lifetime is the file's loads and
  plans;
* an emit the file does not name keeps the lifetime ``init`` wrote;
* an entry the bundle would refuse is refused naming ``lifetimes[i]``, without quoting what the
  file wrote;
* a file with no ``lifetimes`` writes the bytes it wrote before.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from flux_engine.cli._init import run_init
from flux_engine.stages.plan import plan

from ._written import bundle_digests
from .test_init_history_parent_lifetime import _block, _library, _library_profile

pytestmark = pytest.mark.integration

LIFETIME: Dict[str, Any] = {
    "emit": "member",
    "start": "joined_on",
    "end": "left_on",
    "duration": {"bins": ["2200", "2400", "2900"], "binWeights": ["0.4", "0.6"], "closed": "lower"},
}

HISTORY: Dict[str, Any] = {
    "emit": "plan_version",
    "entities": 1000,
    "parent": {"relationship": "member", "minChildren": 1, "lifetime": True},
    "versions": {"bins": ["1", "2", "4"], "binWeights": ["0.6", "0.4"]},
    "start": {"bins": ["2025-06-01", "2025-09-01"], "binWeights": ["1"]},
    "length": {"bins": ["30", "90", "365"], "binWeights": ["0.5", "0.5"], "closed": "lower"},
    "until": "2025-12-31",
    "chain": "nextStart",
}


def _file(*lifetimes: Dict[str, Any]) -> Dict[str, Any]:
    document: Dict[str, Any] = {
        "timeBounds": {"start": "2024-01-01", "end": "2025-12-31"},
        "history": [copy.deepcopy(HISTORY)],
    }
    if lifetimes:
        document["lifetimes"] = [copy.deepcopy(item) for item in lifetimes]
    return document


def _init(tmp_path: Path, document: Dict[str, Any], *, pair: bool = True) -> Any:
    profile = _library_profile(lives=True, long_lives=pair)
    profile["tables"]["plan_version"].pop("history", None)
    (tmp_path / "plans.fluid.yml").write_text(_library(lives=True), encoding="utf-8")
    (tmp_path / "plans.profile.json").write_text(json.dumps(profile), encoding="utf-8")
    (tmp_path / "history.yml").write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "plans.fluid.yml"),
        profile=str(tmp_path / "plans.profile.json"),
        history=str(tmp_path / "history.yml"),
    )


def _lifetimes(tmp_path: Path) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = _block(tmp_path).get("lifetimes", [])
    return found


def test_a_history_inside_a_parent_whose_lifetime_the_file_gives_plans(tmp_path: Path) -> None:
    result = _init(tmp_path, _file(LIFETIME))
    assert result.exit_code == 0, result.stderr
    assert _lifetimes(tmp_path) == [LIFETIME]
    (history,) = _block(tmp_path)["history"]
    assert history["parent"]["lifetime"] is True
    planned = plan(
        tmp_path / "bundle",
        state_dir=tmp_path / "state",
        profile=tmp_path / "plans.profile.json",
        stage=False,
    )
    assert planned.success, planned.stderr
    notes = {item["subject"]: item["assumption"] for item in result.artifacts["notes"]}
    assert notes["member: lifetimes"] == "declared by --history history.yml"


def test_the_files_lifetime_replaces_the_one_init_would_write(tmp_path: Path) -> None:
    own = tmp_path / "own"
    own.mkdir()
    assert _init(own, _file()).exit_code == 0
    (init_wrote,) = _lifetimes(own)
    assert init_wrote["duration"] != LIFETIME["duration"]
    given = tmp_path / "given"
    given.mkdir()
    assert _init(given, _file(LIFETIME)).exit_code == 0
    (kept,) = _lifetimes(given)
    assert kept == LIFETIME


def test_a_history_emit_is_given_no_lifetime(tmp_path: Path) -> None:
    # A history's emit takes its dates from the history, so a lifetime over them is refused.
    result = _init(tmp_path, _file({**LIFETIME, "emit": "plan_version"}))
    assert result.exit_code != 0
    assert "lifetimes[0]" in result.stderr


def test_a_file_with_no_lifetimes_writes_the_bytes_it_wrote_before(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert _init(plain, _file()).exit_code == 0
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _init(empty, {**_file(), "lifetimes": []}).exit_code == 0
    assert bundle_digests(plain) == bundle_digests(empty)


@pytest.mark.parametrize(
    "entry, problem",
    [
        ({**LIFETIME, "emit": "nowhere"}, "names no expose init writes"),
        ({**LIFETIME, "end": "member_id"}, "names no DATE or TIMESTAMP column"),
        ({**LIFETIME, "start": "no_such_column"}, "names no DATE or TIMESTAMP column"),
        ({**LIFETIME, "colour": "red"}, "carries a key a lifetimes entry does not read"),
        ({**LIFETIME, "end": "joined_on"}, "as its start and as its end"),
        ({"emit": "member", "start": None, "end": None}, "each the name of a column"),
    ],
)
def test_an_entry_the_bundle_would_refuse_is_refused_naming_it(
    tmp_path: Path, entry: Dict[str, Any], problem: str
) -> None:
    result = _init(tmp_path, _file(entry))
    assert result.exit_code != 0
    assert "--history history.yml: lifetimes[0]" in result.stderr
    assert problem in result.stderr
    for value in ("nowhere", "no_such_column", "colour", "red"):
        assert value not in result.stderr


def test_a_start_and_an_end_of_two_types_are_refused(tmp_path: Path) -> None:
    contract = _library(lives=True).replace(
        "- { name: left_on, type: DATE }", "- { name: left_on, type: TIMESTAMP }"
    )
    document = _file(LIFETIME)
    (tmp_path / "plans.fluid.yml").write_text(contract, encoding="utf-8")
    profile = _library_profile(lives=True)
    profile["tables"]["plan_version"].pop("history", None)
    (tmp_path / "plans.profile.json").write_text(json.dumps(profile), encoding="utf-8")
    (tmp_path / "history.yml").write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    result = run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "plans.fluid.yml"),
        profile=str(tmp_path / "plans.profile.json"),
        history=str(tmp_path / "history.yml"),
    )
    assert result.exit_code != 0
    assert "lifetimes[0]" in result.stderr
    assert "same kind of column" in result.stderr


def test_two_entries_for_one_emit_are_refused_naming_the_second(tmp_path: Path) -> None:
    result = _init(tmp_path, _file(LIFETIME, copy.deepcopy(LIFETIME)))
    assert result.exit_code != 0
    assert "lifetimes[1]" in result.stderr
    assert "lifetimes[0]" in result.stderr


def test_a_lifetimes_entry_that_is_not_a_mapping_is_refused(tmp_path: Path) -> None:
    document = _file()
    document["lifetimes"] = ["member"]
    result = _init(tmp_path, document)
    assert result.exit_code != 0
    assert "lifetimes[0] is not a mapping" in result.stderr
