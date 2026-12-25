# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``history:`` and ``counts:`` lines ``verify`` counts, counted a second time in DuckDB.

The second count is written from the documents. Which lines there are is what the declarations
call for, never what ``verify`` lists. Where an entity is left open, by a tie between versions or
by the known gap of ``history:one_current`` (test_second_count_gaps.py), the second count gives a
low and a high number and ``verify`` must lie between them.

No world here holds a parent that is itself a history.
"""

from __future__ import annotations

import importlib
from typing import Any, Dict, List, Set, Tuple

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


def _engine(tables: Tables, variant: str) -> Dict[Tuple[str, str], Tuple[int, int]]:
    """``verify``'s history and counts lines, as (satisfied, total)."""
    model = model_from_contract(worlds.CONTRACT)
    stored = {
        name: stored_rows(model, name, list(worlds.TYPES[name]), rows)
        for name, rows in tables.items()
    }
    entry = worlds.history(variant)
    extension = {"history": {key: value for key, value in entry.items() if key != "emit"}}
    histories = history_entries_of(extension, "vehicle_version")
    counts = read_counts_block(
        worlds.COUNTS, emits=frozenset(worlds.TYPES), where="counts", code=get("FLX-3105")
    )
    lifetimes = {"depot": ("opened_on", "closed_on")}
    sources = {
        "vehicle_version": RuleSource(
            extension=extension, histories=histories, lifetimes=lifetimes
        ),
        "bay": RuleSource(counts=counts, histories=histories),
    }
    return {
        (expose, share.rule_id): (share.holds.satisfied, share.holds.total)
        for expose, source in sources.items()
        for share in score_rules(worlds.CONTRACT, expose, stored, source).shares
        if share.rule_id.startswith(_PREFIXES)
    }


def _second(tables: Tables, variant: str) -> Dict[Tuple[str, str], Tuple[int, int, int]]:
    """The same lines from DuckDB, as (at least, at most, total) satisfied."""
    con = _load(tables, worlds.TYPES)
    bundle = worlds.bundle(variant)
    found = history_lines(con, worlds.CONTRACT, bundle, "vehicle_version")
    out = {("vehicle_version", name): held for name, held in found.items()}
    counted = counts_lines(con, worlds.CONTRACT, bundle, "bay")
    out.update({("bay", name): held for name, held in counted.items()})
    return out


def _compare(tables: Tables, variant: str) -> Set[str]:
    """Compare every line over *tables*, and give the lines that some entity or parent breaks."""
    counted, lines = _second(tables, variant), _engine(tables, variant)
    assert sorted(counted) == sorted(lines)
    for key, (low, high, total) in counted.items():
        satisfied, held = lines[key]
        assert held == total and low <= satisfied <= high, (key, lines[key], counted[key])
    return {name for (_, name), (_, high, total) in counted.items() if high < total}


@pytest.mark.parametrize("variant", sorted(worlds.VARIANTS))
def test_the_lines_are_the_declared_ones(variant: str) -> None:
    called = {
        line
        for line in declared(worlds.CONTRACT, worlds.bundle(variant))
        if line[1].startswith(_PREFIXES)
    }
    assert set(_engine(worlds.right_rows(0, variant), variant)) == called


@pytest.mark.parametrize("variant", sorted(worlds.VARIANTS))
@pytest.mark.parametrize("seed", SEEDS)
def test_right_rows_hold_every_history_line(seed: int, variant: str) -> None:
    tables = worlds.right_rows(seed, variant)
    assert _compare(tables, variant) == set()
    for low, high, total in _second(tables, variant).values():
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
