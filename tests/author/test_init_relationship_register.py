# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The parameter register labels the numbers ``init`` writes from joined-row statistics.

A rule's ``target`` and the bins and weights of a draw read from a relationship's statistics rest
on the profile: the register says so, citing the statistic, instead of counting them as defaults.
A number the bundle already held keeps the label it had.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping

import pytest
import yaml

from flux_engine.author.relationship_settings import plan_relationship_settings
from flux_engine.cli._init import run_init
from flux_engine.seam.keys import compile_keys
from tests.author.test_init_relationship_settings import (
    NAMESPACE,
    SHARE,
    WEIGHTS,
    WITHIN_YIELD,
    _contract,
    _profile,
)

pytestmark = pytest.mark.integration

#: Where the garden's rule sits in the Simulation, as a register pointer.
RULE = f"/extensions/{NAMESPACE.replace('/', '~1')}/emits/harvest/invariants/weight_within_yield"
SHARE_STATISTIC = {
    "pointer": "/relationships/0/rules/0/statistics/0",
    "definition": "levelHistogram/1",
}
WEIGHTS_STATISTIC = {
    "pointer": "/relationships/0/expressions/0/statistics/0",
    "definition": "marginalHistogram/1",
}


def _init(tmp_path: Path, profile: Dict[str, Any]) -> Any:
    (tmp_path / "c.fluid.yaml").write_text(_contract(WITHIN_YIELD), encoding="utf-8")
    (tmp_path / "p.json").write_text(json.dumps(profile), encoding="utf-8")
    result = run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "c.fluid.yaml"),
        profile=str(tmp_path / "p.json"),
    )
    assert result.exit_code == 0, result.stderr
    return result


def _register(tmp_path: Path) -> List[Dict[str, Any]]:
    text = (tmp_path / "bundle" / "simulation.flux.yml").read_text(encoding="utf-8")
    entries: List[Dict[str, Any]] = yaml.safe_load(text)["extensions"][NAMESPACE]["parameters"]
    return entries


def _line(result: Any) -> Dict[str, int]:
    """The shares of the one line of the report that counts the register's numbers."""
    (line,) = [item for item in result.stdout.splitlines() if item.startswith("parameters: ")]
    found = {word: int(count) for count, word in re.findall(r"(\d+) (?:from the )?(\w+)", line)}
    return {
        "declared": found["declared"],
        "profile": found["pinned"],
        "assumed": found["assumed"],
        "default": found["default"],
    }


def _at(entries: List[Dict[str, Any]], tail: str) -> Dict[str, Any]:
    (entry,) = [item for item in entries if item["pointer"] == f"{RULE}/{tail}"]
    return entry


def test_the_numbers_read_from_joined_rows_rest_on_the_profile(tmp_path: Path) -> None:
    _init(tmp_path, _profile(SHARE, WEIGHTS))
    entries = _register(tmp_path)
    for index in range(4):
        entry = _at(entries, f"distribution/bins/{index}")
        assert entry["source"] == "profile" and entry["statistic"] == WEIGHTS_STATISTIC
    for index in range(3):
        entry = _at(entries, f"distribution/binWeights/{index}")
        assert entry["source"] == "profile" and entry["statistic"] == WEIGHTS_STATISTIC
    target = _at(entries, "target")
    assert target["source"] == "profile" and target["statistic"] == SHARE_STATISTIC
    under_rule = [item for item in entries if item["pointer"].startswith(f"{RULE}/")]
    assert len(under_rule) == 8 and {item["source"] for item in under_rule} == {"profile"}


def test_the_twelve_numbers_are_counted_as_resting_on_the_profile(tmp_path: Path) -> None:
    counts = _line(_init(tmp_path, _profile(SHARE, WEIGHTS)))
    # The rule's eight, the four edges of the histogram `verify` compares, and its row count. The
    # two statistics it compares have an assumed tolerance each.
    assert counts == {"declared": 38, "profile": 13, "assumed": 22, "default": 3}


def test_a_profile_without_joined_row_statistics_gives_the_register_it_gave(
    tmp_path: Path,
) -> None:
    counts = _line(_init(tmp_path, _profile()))
    assert counts == {"declared": 24, "profile": 1, "assumed": 20, "default": 3}
    assert not [item for item in _register(tmp_path) if "/invariants/" in item["pointer"]]


def _plan(profile: Dict[str, Any]) -> Any:
    contract = yaml.safe_load(_contract(WITHIN_YIELD))
    return plan_relationship_settings(
        contract, profile, compile_keys(contract), frozenset({"plot", "harvest"})
    )


def test_a_number_the_bundle_already_holds_is_not_claimed_by_the_profile() -> None:
    plan = _plan(_profile(SHARE, WEIGHTS))
    held: Mapping[str, Any] = {"weight_within_yield": {"target": "7"}}
    emits: Dict[str, Any] = {"harvest": {"invariants": copy.deepcopy(held)}}
    places = [place for place, _, _ in plan.written_numbers(plan.merge_into(emits))]
    rule = ("emits", "harvest", "invariants", "weight_within_yield")
    assert rule + ("target",) not in places
    assert rule + ("distribution", "bins", "3") in places
    assert rule + ("distribution", "binWeights", "2") in places
    assert len(places) == 7


def test_a_bundle_that_holds_every_setting_has_nothing_to_claim() -> None:
    plan = _plan(_profile(SHARE, WEIGHTS))
    emits: Dict[str, Any] = {
        "harvest": {
            "invariants": {
                "weight_within_yield": {"target": "7", "generates": "weight_kg", "distribution": {}}
            }
        }
    }
    assert plan.written_numbers(plan.merge_into(emits)) == []


def test_each_number_names_the_statistic_it_was_read_from() -> None:
    plan = _plan(_profile(SHARE, WEIGHTS))
    sources = {
        place[-1] if place[-1] == "target" else place[-2]: tokens
        for place, tokens, _ in plan.written_numbers(plan.merge_into({"harvest": {}}))
    }
    assert sources == {
        "target": ("relationships", "0", "rules", "0", "statistics", "0"),
        "bins": ("relationships", "0", "expressions", "0", "statistics", "0"),
        "binWeights": ("relationships", "0", "expressions", "0", "statistics", "0"),
    }
