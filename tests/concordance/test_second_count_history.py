# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``history:`` and ``counts:`` lines ``verify`` counts, counted a second time in DuckDB.

The second count is written from the documents. Which lines there are is what the declarations
call for, never what ``verify`` lists. Where an entity is left open, by a tie between versions or
by an ``openEnd`` value that also reads as a closed end, the second count gives a low and a high
number and ``verify`` must lie between them.

No world here holds a parent that is itself a history.
"""

from __future__ import annotations

import importlib
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple

import pytest

from flux_engine.concordance.rule_shares import RuleSource, score_rules, stored_rows
from flux_engine.core.errors import get
from flux_engine.generator.rules import model_from_contract
from flux_engine.seam.counts import read_counts_block
from flux_engine.seam.history import history_entries_of

from .second_count import counts_lines, declared, history_lines
from .second_count import worlds_history as worlds
from .test_second_count_rows import BREAKS, SEEDS, _load

duckdb = pytest.importorskip("duckdb")
#: Registers the error codes the readers below refuse with.
importlib.import_module("flux_engine.stages.verify")

pytestmark = pytest.mark.unit

Tables = Dict[str, List[List[Any]]]
_PREFIXES = ("history:", "counts:")
_NAMESPACE = "com.agentics.flux/1"


def _engine(
    tables: Tables, variant: str, bundle: Dict[str, Any], hidden: FrozenSet[Tuple[str, str]]
) -> Dict[Tuple[str, str], Tuple[int, int]]:
    """``verify``'s history and counts lines, as (satisfied, total)."""
    contract, types = worlds.contract(variant), worlds.types(variant)
    model = model_from_contract(contract)
    stored = {}
    for name, rows in tables.items():
        kept = [c for c in types[name] if (name, c) not in hidden]
        stored[name] = stored_rows(model, name, kept, [_cut(r, types[name], kept) for r in rows])
    entry = bundle["extensions"][_NAMESPACE]["history"][0]
    extension = {"history": {key: value for key, value in entry.items() if key != "emit"}}
    histories = history_entries_of(extension, "vehicle_version")
    counts = read_counts_block(
        worlds.COUNTS, emits=frozenset(types), where="counts", code=get("FLX-3105")
    )
    lifetimes = {"depot": ("opened_on", "closed_on")}
    sources = {
        "vehicle_version": RuleSource(
            extension=extension, histories=histories, lifetimes=lifetimes, hidden=hidden
        ),
        "bay": RuleSource(counts=counts, histories=histories, hidden=hidden),
    }
    return {
        (expose, share.rule_id): (share.holds.satisfied, share.holds.total)
        for expose, source in sources.items()
        for share in score_rules(contract, expose, stored, source).shares
        if share.rule_id.startswith(_PREFIXES)
    }


def _cut(row: List[Any], columns: Dict[str, str], kept: List[str]) -> List[Any]:
    return [cell for column, cell in zip(columns, row, strict=True) if column in kept]


def _second(
    tables: Tables, variant: str, bundle: Dict[str, Any], hidden: FrozenSet[Tuple[str, str]]
) -> Dict[Tuple[str, str], Tuple[int, int, int]]:
    """The same lines from DuckDB, as (at least, at most, total) satisfied."""
    contract, types = worlds.contract(variant), worlds.types(variant)
    kept = {n: {c: t for c, t in types[n].items() if (n, c) not in hidden} for n in types}
    rows = {n: [_cut(r, types[n], list(kept[n])) for r in tables[n]] for n in tables}
    con = _load(rows, kept)
    found = history_lines(con, contract, bundle, "vehicle_version")
    out = {("vehicle_version", name): held for name, held in found.items()}
    counted = counts_lines(con, contract, bundle, "bay")
    out.update({("bay", name): held for name, held in counted.items()})
    return out


def _compare(
    tables: Tables,
    variant: str,
    bundle: Optional[Dict[str, Any]] = None,
    hidden: FrozenSet[Tuple[str, str]] = frozenset(),
) -> Set[str]:
    """Compare every line over *tables*, and give the lines that some entity or parent breaks."""
    bundle = bundle or worlds.bundle(variant)
    tables = worlds.written(tables, variant)
    counted = _second(tables, variant, bundle, hidden)
    lines = _engine(tables, variant, bundle, hidden)
    assert sorted(counted) == sorted(lines)
    for key, (low, high, total) in counted.items():
        satisfied, held = lines[key]
        assert held == total and low <= satisfied <= high, (key, lines[key], counted[key])
    return {name for (_, name), (_, high, total) in counted.items() if high < total}


@pytest.mark.parametrize("variant", sorted(worlds.VARIANTS))
def test_the_lines_are_the_declared_ones(variant: str) -> None:
    bundle = worlds.bundle(variant)
    tables = worlds.written(worlds.right_rows(0, variant), variant)
    called = {
        line for line in declared(worlds.contract(variant), bundle) if line[1].startswith(_PREFIXES)
    }
    assert set(_engine(tables, variant, bundle, frozenset())) == called


def test_a_parent_minimum_of_nought_calls_for_no_line() -> None:
    variant = next(iter(worlds.VARIANTS))
    bundle = worlds.bundle(variant)
    bundle["extensions"][_NAMESPACE]["history"][0]["parent"]["minChildren"] = 0
    tables = worlds.right_rows(0, variant)
    called = {
        line for line in declared(worlds.contract(variant), bundle) if line[1].startswith(_PREFIXES)
    }
    assert set(_engine(tables, variant, bundle, frozenset())) == called
    assert ("vehicle_version", "history:min_children") not in called
    assert _compare(tables, variant, bundle) == set()


def test_a_hidden_lifetime_column_still_closes_the_history_with_its_parent() -> None:
    variant = "closed only with the parent"
    bundle = worlds.bundle(variant)
    emits = bundle["extensions"][_NAMESPACE]["emits"]
    emits["depot"]["hiddenColumns"] = [{"name": "closed_on"}]
    hidden = frozenset({("depot", "closed_on")})
    assert _compare(worlds.right_rows(0, variant), variant, bundle, hidden) == set()


@pytest.mark.parametrize("variant", sorted(worlds.VARIANTS))
@pytest.mark.parametrize("seed", SEEDS)
def test_right_rows_hold_every_history_line(seed: int, variant: str) -> None:
    tables = worlds.right_rows(seed, variant)
    assert _compare(tables, variant) == set()
    stored = worlds.written(tables, variant)
    for low, high, total in _second(stored, variant, worlds.bundle(variant), frozenset()).values():
        assert low == high == total > 0


@pytest.mark.parametrize("breaks", [count for count in BREAKS if count])
@pytest.mark.parametrize("variant", sorted(worlds.VARIANTS))
@pytest.mark.parametrize("seed", SEEDS)
def test_broken_history_rows_are_counted_alike(seed: int, variant: str, breaks: int) -> None:
    tables = worlds.broken(seed * 100 + breaks, worlds.right_rows(seed, variant), breaks)
    _compare(tables, variant)


def test_every_history_line_is_broken_somewhere() -> None:
    violated: Set[str] = set()
    for variant in sorted(worlds.VARIANTS):
        for seed in range(16):
            tables = worlds.broken(seed, worlds.right_rows(seed, variant), 12)
            violated |= _compare(tables, variant)
    assert violated == {
        "history:no_gaps_no_overlap",
        "history:one_current",
        "history:ended_is_last",
        "history:open_end",
        "history:within_parent",
        "history:min_children",
        "history:parent_when",
        "counts:depot.minChildren",
        "counts:depot.parentWhen",
    }


def test_an_open_version_that_carries_the_end_value_breaks_one_current() -> None:
    variant = "next start, last version closed"
    tables = worlds.right_rows(0, variant)
    columns = list(worlds.TYPES["vehicle_version"])
    # The first vehicle has ended: its last version carries the value and is closed. Open it.
    last = [row for row in tables["vehicle_version"] if row[columns.index("vehicle_id")] == 0][-1]
    if last[columns.index("status")] != "retired" or not last[columns.index("valid_to")]:
        pytest.fail("the world's first vehicle has not ended")
    last[columns.index("valid_to")] = None
    model = model_from_contract(worlds.CONTRACT)
    stored = {
        name: stored_rows(model, name, list(worlds.TYPES[name]), rows)
        for name, rows in tables.items()
    }
    entry = worlds.history(variant)
    extension = {"history": {key: value for key, value in entry.items() if key != "emit"}}
    source = RuleSource(
        extension=extension, histories=history_entries_of(extension, "vehicle_version")
    )
    found = score_rules(worlds.CONTRACT, "vehicle_version", stored, source)
    (held,) = [s.holds for s in found.shares if s.rule_id == "history:one_current"]
    assert (held.satisfied, held.total) == (7, 8)
