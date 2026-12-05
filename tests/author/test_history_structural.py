# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A tracked column's ``structural`` pairs: the moves the source rules out are never drawn.

A garden's leases are active, paused or closed. The release (profile format 1-6-0) declares two
moves structural: a paused lease never closes before it is active again, and a closed lease
reopens as active, never paused. ``init`` writes no row that makes such a move, whether the
release publishes its group, noisily or exactly, or withholds it, and a run never makes one
(PROFILE-SPEC.md sections 3a and 5). A level every move out of which is ruled out is one the
column never leaves: the contract's end marker holds it, and without one the column is carried.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import pytest

from flux_engine.author import history

from ._written import emitted_rows
from .test_history_declared_catalogue import _noisy, _profile
from .test_history_init import _entries, _init, _levels, _transitions

pytestmark = pytest.mark.integration

STATES = ["ACTIVE", "CLOSED", "PAUSED"]
RULED = [{"from": "PAUSED", "to": "CLOSED"}, {"from": "CLOSED", "to": "PAUSED"}]
MOVES: Dict[str, Optional[List[int]]] = {
    "ACTIVE": [0, 200, 300],
    "CLOSED": [100, 0, 0],
    "PAUSED": [250, 0, 0],
}

GARDEN = """\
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
        - { name: status, type: STRING, required: true }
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
"""

#: ``GARDEN`` whose leases end closed: the closed version is a lease's last.
ENDS_CLOSED = GARDEN.replace(
    "        - { name: lease_no, type: natural, expr: lease_no }\n",
    "        - name: lease_no\n"
    "          type: natural\n"
    "          expr: lease_no\n"
    "          lifecycle:\n"
    "            endMarker: { column: status, value: CLOSED }\n",
)


def _garden(
    moves: Optional[Dict[str, Optional[List[int]]]] = None,
    structural: Optional[List[Dict[str, str]]] = RULED,
    noisy: bool = True,
) -> Dict[str, Any]:
    """The garden's release, tracking the lease's status; *moves* by group, ``None`` if withheld."""
    profile = _profile()
    del profile["references"]
    lease = profile["tables"]["lease"]
    del lease["columns"]["plant_id"]
    lease["columns"]["status"] = {
        "domain": "category",
        "statistics": [_levels(STATES, [1100, 300, 450], 1850)],
    }
    transitions = _transitions("status", STATES, {})
    transitions["groups"] = [
        (
            {"group": group, "status": "C"}
            if counts is None
            else {"group": group, "k": sum(counts), "levelCounts": counts, "status": "F"}
        )
        for group, counts in (MOVES if moves is None else moves).items()
    ]
    if noisy:
        transitions = _noisy(transitions)
    else:
        transitions["disclosure"] = "none"
    column: Dict[str, Any] = {
        "initial": _noisy(_levels(STATES, [800, 50, 150], 1000)),
        "transitions": transitions,
    }
    if structural is not None:
        column["structural"] = copy.deepcopy(structural)
        if noisy:
            _zero_structural(column)
    lease["history"]["columns"] = {"status": column}
    return profile


def _zero_structural(column: Dict[str, Any]) -> None:
    """Write each structural cell of a noisy transitions as the text ``0``, as the profiler does."""
    transitions = column["transitions"]
    for pair in column["structural"]:
        for group in transitions["groups"]:
            if group["group"] == pair["from"]:
                group["noisyCounts"][transitions["levels"].index(pair["to"])] = "0"


def _rows(tmp_path: Path, profile: Dict[str, Any], contract: str = GARDEN) -> Dict[str, Any]:
    """The transitions ``init`` writes for the lease's status from *profile*."""
    _init(tmp_path, profile, contract)
    (entry,) = _entries(tmp_path)
    (tracked,) = entry["tracked"]
    assert tracked["column"] == "status"
    found: Dict[str, Any] = tracked["transitions"]
    return found


def _chains(tmp_path: Path) -> List[List[str]]:
    """Each lease's status over its versions, in order, from a run of the bundle."""
    leases = emitted_rows(tmp_path, "lease", "plans.profile.json", verify=True)
    by_lease: Dict[int, List[str]] = {}
    for row in sorted(leases, key=lambda row: (row[1], row[4])):
        by_lease.setdefault(row[1], []).append(row[3])
    return list(by_lease.values())


def _moves(chains: List[List[str]]) -> Set[Tuple[str, str]]:
    pairs = (zip(chain, chain[1:], strict=False) for chain in chains)
    return {(a, b) for moved in pairs for a, b in moved if a != b}


@pytest.mark.parametrize("noisy", [True, False], ids=["noisy", "exact"])
def test_a_release_writes_no_ruled_out_move(tmp_path: Path, noisy: bool) -> None:
    rows = _rows(tmp_path, _garden(noisy=noisy))
    assert set(rows["ACTIVE"]) == {"CLOSED", "PAUSED"}
    assert list(rows["CLOSED"]) == ["ACTIVE"] and list(rows["PAUSED"]) == ["ACTIVE"]


def test_a_run_makes_no_ruled_out_move(tmp_path: Path) -> None:
    _rows(tmp_path, _garden())
    moves = _moves(_chains(tmp_path))
    assert ("ACTIVE", "CLOSED") in moves and ("CLOSED", "ACTIVE") in moves
    assert not moves & {("PAUSED", "CLOSED"), ("CLOSED", "PAUSED")}


def test_a_withheld_group_moves_evenly_to_the_moves_left(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _garden({**MOVES, "CLOSED": None}, noisy=False))
    assert rows["CLOSED"] == {"ACTIVE": "1"}


def test_a_withheld_group_without_pairs_moves_evenly_to_every_level(tmp_path: Path) -> None:
    """The even row the pairs narrow: without them a withheld group moves to every other level."""
    rows = _rows(tmp_path, _garden({**MOVES, "CLOSED": None}, structural=None, noisy=False))
    assert rows["CLOSED"] == {"ACTIVE": "0.5", "PAUSED": "0.5"}


def _closed_for_good(noisy: bool, withheld: bool = False) -> Dict[str, Any]:
    """The garden whose closed lease is never reopened: every move out of CLOSED is ruled out."""
    moves = {**MOVES, "CLOSED": None if withheld else [0, 120, 0], "PAUSED": [250, 120, 0]}
    pairs = [{"from": "CLOSED", "to": "ACTIVE"}, {"from": "CLOSED", "to": "PAUSED"}]
    return _garden(moves, pairs, noisy)


@pytest.mark.parametrize(
    ("noisy", "withheld"), [(True, False), (False, False), (False, True)], ids=str
)
def test_a_level_never_left_is_carried_without_an_end_marker(
    tmp_path: Path, noisy: bool, withheld: bool
) -> None:
    result = _init(tmp_path, _closed_for_good(noisy, withheld), GARDEN)
    assert not any(entry.get("tracked") for entry in _entries(tmp_path))
    assert "rules out every move out of the level 'CLOSED'" in result.stdout


def test_an_end_marker_holds_a_level_never_left(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _closed_for_good(noisy=True), ENDS_CLOSED)
    assert "CLOSED" not in rows
    chains = _chains(tmp_path)
    assert any("CLOSED" in chain for chain in chains)
    for chain in chains:
        assert "CLOSED" not in chain[:-1], chain


def test_the_end_markers_level_is_no_way_out_of_a_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A move into the end marker's level ends the entity and is no row's target, so a level whose
    other moves out are all ruled out is one the column never leaves, and the reason says so."""
    reasons: List[Any] = []
    candidate = history._track_candidate

    def kept(name: str, *args: Any) -> Any:
        found = candidate(name, *args)
        reasons.append(found)
        return found

    monkeypatch.setattr(history, "_track_candidate", kept)
    moves = {**MOVES, "PAUSED": [0, 250, 0]}
    _init(tmp_path, _garden(moves, [{"from": "PAUSED", "to": "ACTIVE"}]), ENDS_CLOSED)
    assert not any(entry.get("tracked") for entry in _entries(tmp_path))
    (reason,) = reasons
    assert "rules out every move out of the level 'PAUSED'" in reason, reason
