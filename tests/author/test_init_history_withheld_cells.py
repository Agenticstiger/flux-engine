# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` tracks a column whose published moves withhold some cells (ADR 0017, amendment of 2026-12-01).

A release that withholds a few cells of a tracked column's ``transitions``, or one whole row of it,
still says how the column moves. Before, a withheld row left a level with no way out and a table
whose moves were all in withheld cells read as one that never moves, so the column was carried and
every later version kept its first value. Pinned here:

* a withheld cell of a published row is censored: it shares what the row's published size leaves,
  and a row whose only moves are withheld cells still moves the column;
* a withheld row is censored too: it moves evenly to every level it can move to, and the ledger
  and the notes say which rows were read that way;
* a ``transitions`` withheld whole is still carried, since it says nothing of any move;
* a table that withholds nothing writes the entry it always did;
* the bundle plans, and its run moves the column out of the withheld row's level.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, List, Sequence

import pytest

from flux_engine.author.history import _censored_rows, _moves, _Skip

from ._written import bundle_digests, emitted_rows, plan_written
from .test_history_init import (
    HISTORY,
    TIER,
    _entries,
    _init,
    _namespace,
    _profile,
    _states,
    _two_columns,
)

pytestmark = pytest.mark.integration

TRANSITIONS = f"{HISTORY}/columns/tier/transitions"


def _tier(profile: Dict[str, Any]) -> Dict[str, Any]:
    found: Dict[str, Any] = profile["tables"]["plan_version"]["history"]["columns"]["tier"]
    return found


def _withheld_row(level: str) -> Dict[str, Any]:
    """The profile whose row of the tier's moves out of *level* is withheld whole."""
    found = copy.deepcopy(_profile())
    groups: List[Dict[str, Any]] = _tier(found)["transitions"]["groups"]
    at = [group["group"] for group in groups].index(level)
    groups[at] = {"group": level, "status": "C"}
    return found


def _withheld_cells() -> Dict[str, Any]:
    """The profile whose every move of the tier is a withheld cell, each row's size published."""
    found = copy.deepcopy(_profile())
    groups: List[Dict[str, Any]] = _tier(found)["transitions"]["groups"]
    for group in groups:
        own = TIER.index(group["group"])
        group["levelCounts"] = [0 if at == own else None for at in range(len(TIER))]
        group["cellStatus"] = ["F" if at == own else "C" for at in range(len(TIER))]
    return found


def _tracked(tmp_path: Path) -> List[Dict[str, Any]]:
    (entry,) = _entries(tmp_path)
    found: List[Dict[str, Any]] = entry.get("tracked", [])
    return found


def test_a_withheld_row_is_read_as_an_even_move_to_the_other_levels(tmp_path: Path) -> None:
    _init(tmp_path, _withheld_row("pro"))
    (tracked,) = _tracked(tmp_path)
    assert tracked["column"] == "tier"
    assert tracked["transitions"] == {
        "basic": {"plus": "0.75", "pro": "0.25"},
        "plus": {"basic": "0.333333333", "pro": "0.666666667"},
        "pro": {"basic": "0.5", "plus": "0.5"},
    }
    assert tracked["initial"] == {"levels": TIER, "levelWeights": ["0.5", "0.35", "0.15"]}


def test_the_ledger_and_the_notes_name_the_withheld_rows(tmp_path: Path) -> None:
    result = _init(tmp_path, _withheld_row("pro"))
    state = _states(result)[TRANSITIONS]
    assert state["state"] == "used"
    assert "withholds the moves out of 'pro'" in state["note"]
    assert "even" in state["note"]
    (note,) = [line for line in result.stdout.splitlines() if "history tracked column" in line]
    assert "'pro'" in note and "tier" in note


def test_a_row_whose_only_moves_are_withheld_cells_still_moves_the_column(tmp_path: Path) -> None:
    result = _init(tmp_path, _withheld_cells())
    (tracked,) = _tracked(tmp_path)
    assert tracked["transitions"] == {
        "basic": {"plus": "0.5", "pro": "0.5"},
        "plus": {"basic": "0.5", "pro": "0.5"},
        "pro": {"basic": "0.5", "plus": "0.5"},
    }
    assert _states(result)[TRANSITIONS]["state"] == "used"


def test_a_transitions_withheld_whole_is_still_carried(tmp_path: Path) -> None:
    found = copy.deepcopy(_profile())
    groups: List[Dict[str, Any]] = _tier(found)["transitions"]["groups"]
    for at, group in enumerate(groups):
        groups[at] = {"group": group["group"], "status": "C"}
    result = _init(tmp_path, found)
    assert _tracked(tmp_path) == []
    assert _states(result)[TRANSITIONS]["state"] == "withheld"


def test_a_table_that_withholds_nothing_writes_the_entry_it_did(tmp_path: Path) -> None:
    result = _init(tmp_path, _profile())
    state = _states(result)[TRANSITIONS]
    assert state["note"] == "the moves between levels of the tracked column, per level"
    assert not [line for line in result.stdout.splitlines() if "history tracked column" in line]
    before = bundle_digests(tmp_path)
    again = tmp_path / "again"
    again.mkdir()
    _init(again, _profile())
    assert bundle_digests(again) == before


def test_the_run_moves_the_column_out_of_the_withheld_rows_level(tmp_path: Path) -> None:
    _init(tmp_path, _withheld_row("pro"))
    plan_written(tmp_path)
    rows = emitted_rows(tmp_path, "plan_version", "plans.profile.json")
    chains: Dict[Any, List[List[Any]]] = {}
    for row in rows:
        chains.setdefault(row[1], []).append(row)
    out_of_pro = set()
    for versions in chains.values():
        ordered = sorted(versions, key=lambda row: row[3])
        for before, after in zip(ordered, ordered[1:], strict=False):
            if before[5] == "pro" and after[5] != "pro":
                out_of_pro.add(after[5])
    assert out_of_pro == {"basic", "plus"}


def test_a_withheld_row_keeps_its_place_in_the_tables_order(tmp_path: Path) -> None:
    _init(tmp_path, _withheld_row("plus"))
    (tracked,) = _tracked(tmp_path)
    assert list(tracked["transitions"]) == TIER
    assert tracked["transitions"]["plus"] == {"basic": "0.5", "pro": "0.5"}


def test_a_withheld_row_writes_no_untracked_share(tmp_path: Path) -> None:
    _init(tmp_path, _withheld_row("pro"))
    (entry,) = _entries(tmp_path)
    assert "untracked" not in entry


def test_a_withheld_row_of_a_level_no_chain_reaches_is_not_read(tmp_path: Path) -> None:
    found = _withheld_row("pro")
    tier = _tier(found)
    tier["initial"]["groups"][0]["levelCounts"] = [1000, 0, 0]
    groups = tier["transitions"]["groups"]
    groups[0].update({"levelCounts": [0, 400, 0], "k": 400})
    groups[1].update({"levelCounts": [300, 0, 0], "k": 300})
    result = _init(tmp_path, found)
    (tracked,) = _tracked(tmp_path)
    assert tracked["transitions"] == {"basic": {"plus": "1"}, "plus": {"basic": "1"}}
    assert "withholds" not in _states(result)[TRANSITIONS]["note"]
    assert not [line for line in result.stdout.splitlines() if "history tracked column" in line]


def _node(
    groups: List[Dict[str, Any]], levels: Sequence[str] = ("a", "b", "c", "d")
) -> Dict[str, Any]:
    return {"definition": "levelHistogram/1", "levels": list(levels), "groups": groups}


def _free(level: str, counts: List[int]) -> Dict[str, Any]:
    return {"group": level, "status": "F", "k": sum(counts), "levelCounts": counts}


def test_an_even_row_leaves_out_its_own_level_the_ended_and_the_dropped_levels() -> None:
    levels = ("a", "b", "c", "d", "e")
    node = _node([{"group": "a", "status": "C"}, _free("b", [3, 0, 0, 0, 0])], levels)
    rows: Dict[str, Dict[str, str]] = {}
    assert _censored_rows(node, rows, levels, "c", ["d"]) == ["a"]
    assert rows == {"a": {"b": "0.5", "e": "0.5"}}


def test_an_even_row_names_only_declared_levels() -> None:
    node = _node(
        [{"group": "a", "status": "C"}, _free("b", [2, 0, 0, 0]), {"group": "d", "status": "C"}]
    )
    rows: Dict[str, Dict[str, str]] = {}
    assert _censored_rows(node, rows, ("a", "b", "c")) == ["a"]
    assert rows == {"a": {"b": "0.5", "c": "0.5"}}


def test_a_move_only_an_ended_or_dropped_level_shows_reads_no_withheld_row() -> None:
    node = _node(
        [{"group": level, "status": "C"} for level in ("a", "b")] + [_free("c", [5, 3, 0, 0])]
    )
    for ended, dropped in (("c", []), (None, ["c"])):
        rows: Dict[str, Dict[str, str]] = {}
        assert _censored_rows(node, rows, ("a", "b", "c", "d"), ended, dropped) == []
        assert rows == {}


def test_even_rows_a_bundle_file_could_not_hold_carry_the_column() -> None:
    levels = tuple(f"x{at:05d}" for at in range(1000))
    groups = [_free(levels[0], [0] + [1] + [0] * 998)]
    groups += [{"group": level, "status": "C"} for level in levels[1:]]
    with pytest.raises(_Skip, match="more rows of its moves than a bundle file could hold"):
        _censored_rows(_node(groups, levels), {}, levels)


@pytest.mark.parametrize(
    ("k", "moves"),
    [(None, True), (10, True), (0, False)],
    ids=["size-withheld", "size-leaves-records", "size-is-the-published-sum"],
)
def test_a_withheld_cell_is_a_move_only_where_the_rows_size_leaves_room(
    k: Any, moves: bool
) -> None:
    group: Dict[str, Any] = {
        "group": "a",
        "status": "F",
        "levelCounts": [0, 0, None, 0],
        "cellStatus": ["F", "F", "C", "F"],
    }
    if k is not None:
        group["k"] = k
    assert _moves(_node([group])) is moves


def _channel_in_withheld_cells(*, reasons: bool) -> Dict[str, Any]:
    """The profile whose channel moves only in withheld cells, beside the tier, with or without reasons."""
    found = copy.deepcopy(_profile())
    history = found["tables"]["plan_version"]["history"]
    for group, own in zip(
        history["columns"]["channel"]["transitions"]["groups"], (0, 1), strict=True
    ):
        group.update(
            {
                "k": 50,
                "levelCounts": [0 if at == own else None for at in range(2)],
                "cellStatus": ["F" if at == own else "C" for at in range(2)],
            }
        )
    if not reasons:
        del history["reasons"]
    return found


def test_a_column_only_withheld_cells_move_is_carried_where_no_reasons_share_the_changes(
    tmp_path: Path,
) -> None:
    result = _init(tmp_path, _channel_in_withheld_cells(reasons=False))
    assert [item["column"] for item in _tracked(tmp_path)] == ["tier"]
    state = _states(result)[f"{HISTORY}/columns/channel/transitions"]
    assert state["state"] == "unused"
    assert "the release does not publish" in state["note"]


def test_a_column_only_withheld_cells_move_is_tracked_beside_published_reasons(
    tmp_path: Path,
) -> None:
    _init(tmp_path, _channel_in_withheld_cells(reasons=True))
    assert [item["column"] for item in _tracked(tmp_path)] == ["channel", "tier"]


def test_the_register_marks_a_withheld_row_assumed_and_cites_the_rest(tmp_path: Path) -> None:
    _init(tmp_path, _withheld_row("pro"))
    register = {
        item["pointer"].split("/history/0/", 1)[1]: item
        for item in _namespace(tmp_path)["parameters"]
        if "/history/0/tracked/" in item["pointer"]
    }
    assert register["tracked/0/transitions/pro"]["source"] == "assumption"
    assert register["tracked/0/transitions"]["source"] == "profile"


def _tier_row_withheld_beside_a_moving_channel(*, reasons: bool) -> Dict[str, Any]:
    """The tier with its row out of 'pro' withheld, beside a channel whose moves are published."""
    found = _two_columns(_withheld_row("pro"))
    if not reasons:
        del found["tables"]["plan_version"]["history"]["reasons"]
    return found


def test_a_column_with_published_moves_and_a_withheld_row_says_so_when_carried(
    tmp_path: Path,
) -> None:
    result = _init(tmp_path, _tier_row_withheld_beside_a_moving_channel(reasons=False))
    assert [item["column"] for item in _tracked(tmp_path)] == ["channel"]
    note = _states(result)[TRANSITIONS]["note"]
    assert _states(result)[TRANSITIONS]["state"] == "unused"
    assert "withholds its moves out of 'pro'" in note
    assert "moves only where" not in note


def test_the_register_marks_a_withheld_row_of_a_later_tracked_column_assumed(
    tmp_path: Path,
) -> None:
    _init(tmp_path, _tier_row_withheld_beside_a_moving_channel(reasons=True))
    assert [item["column"] for item in _tracked(tmp_path)] == ["channel", "tier"]
    register = {
        item["pointer"].split("/history/0/", 1)[1]: item["source"]
        for item in _namespace(tmp_path)["parameters"]
        if "/history/0/tracked/" in item["pointer"]
    }
    assert register["tracked/1/transitions/pro"] == "assumption"
    assert register["tracked/1/transitions"] == "profile"
    assert "tracked/0/transitions/pro" not in register
