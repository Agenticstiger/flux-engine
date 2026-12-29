# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The period, outer level, ``bridge:`` and ``association:`` pairs lines, counted in DuckDB too.

No fixture bundle declares these forms. The world here also declares lifetimes and a date within
one, since each chain starts from them. The second count is written from the documents, and which
lines there are is what the declarations call for, never what ``verify`` lists. Where the
documents leave a row open the second count gives a low and a high number and ``verify`` must lie
between them.

``verify`` holds a period whose start is after its parent's end, which the second count breaks, so
those rows are added to the second count's numbers. The known fault is held in
``test_second_count_gaps.py``.

Uncompared: ``calendar:``, ``exposure:`` and the ``rows:<side>`` lines of an association (their
numbers are distances from a shape of a profile); the lines of a projected history
(``snapshot:``, ``event:``, ``period:``); history lines under a parent that is itself a history;
row rules over a versioned parent, over a path of two steps or with ``previous``; and timestamp
arithmetic.
"""

from __future__ import annotations

import importlib
from datetime import timedelta
from typing import Any, Dict, List, Set, Tuple

import pytest

from flux_engine.concordance.date_facts import date_shares
from flux_engine.concordance.history_checks import rows_as_of
from flux_engine.concordance.rule_shares import RuleSource, score_rules, stored_rows
from flux_engine.core.errors import get
from flux_engine.generator.rules import model_from_contract
from flux_engine.seam.date_lines import contract_step
from flux_engine.seam.date_lines import date_lines as planned_lines
from flux_engine.seam.dates import read_lifetimes_block, read_within_block

from .second_count import date_lines, declared, link_lines, period_start_past_end
from .second_count import worlds_dates as worlds
from .test_second_count_rows import BREAKS, SEEDS, _load

duckdb = pytest.importorskip("duckdb")
#: Registers the error codes the readers below refuse with.
importlib.import_module("flux_engine.stages.verify")

pytestmark = pytest.mark.unit

Tables = Dict[str, List[List[Any]]]
Lines = Dict[Tuple[str, str], Tuple[int, int]]
_NAMESPACE = "com.agentics.flux/1"
_EVERY = {
    ("region", "lifetime:opened_on.closed_on"),
    ("club", "lifetime:opened_on.closed_on"),
    ("membership", "lifetime:began_on.ended_on"),
    ("booking", "lifetime:from_on.to_on"),
    ("club", "within:region.lifetime"),
    ("membership", "within:club.lifetime"),
    ("membership", "within:club.region.lifetime"),
    ("visit", "within:membership.visited_on"),
    ("visit", "within:membership.club.visited_on"),
    ("visit", "within:membership.club.region.visited_on"),
    ("booking", "within:membership.lifetime"),
    ("booking", "within:membership.club.lifetime"),
    ("booking", "within:membership.club.region.lifetime"),
    ("membership", "bridge:club,member"),
    ("day_pass", "association:club,member.pairs"),
}


def _engine(tables: Tables, variant: str) -> Lines:
    """``verify``'s date and pair lines, as (satisfied, total)."""
    contract, types = worlds.contract(variant), worlds.types(variant)
    model = model_from_contract(contract)
    stored = {n: stored_rows(model, n, list(types[n]), rows) for n, rows in tables.items()}
    namespace = worlds.bundle()["extensions"][_NAMESPACE]
    emits, code = frozenset(types), get("FLX-3105")
    planned = planned_lines(
        read_lifetimes_block(namespace["lifetimes"], emits=emits, where="lifetimes", code=code),
        read_within_block(namespace["within"], emits=emits, where="within", code=code),
        contract_step(contract),
    )
    shares = list(date_shares(planned, rows_as_of(model, stored, (), ())))
    for expose in types:
        extension = {
            key: [entry for entry in namespace[key] if entry["emit"] == expose]
            for key in ("bridges", "associations")
        }
        source = RuleSource(extension=extension)
        shares += score_rules(contract, expose, stored, source).shares
    return {(s.expose_id, s.rule_id): (s.holds.satisfied, s.holds.total) for s in shares}


def _second(tables: Tables, variant: str) -> Dict[Tuple[str, str], Tuple[int, int, int]]:
    """The same lines from DuckDB, as (at least, at most, total) rows that hold."""
    contract, bundle = worlds.contract(variant), worlds.bundle()
    con = _load(tables, worlds.types(variant))
    out = {}
    for expose in worlds.TYPES:
        for count in (date_lines, link_lines):
            held = count(con, contract, bundle, expose)
            out.update({(expose, name): line for name, line in held.items()})
        for name, past in period_start_past_end(con, contract, bundle, expose).items():
            low, high, total = out[(expose, name)]
            out[(expose, name)] = (low + past, high + past, total)
    return out


def _compare(tables: Tables, variant: str) -> Set[Tuple[str, str]]:
    """Compare every line over *tables*, and give the lines that some row breaks."""
    return _compare_written(worlds.written(tables, variant), variant)


def _compare_written(stored: Tables, variant: str) -> Set[Tuple[str, str]]:
    """:func:`_compare` over rows as a run writes them."""
    counted, lines = _second(stored, variant), _engine(stored, variant)
    assert sorted(counted) == sorted(lines)
    for key, (low, high, total) in counted.items():
        satisfied, held = lines[key]
        assert held == total and low <= satisfied <= high, (key, lines[key], counted[key])
    return {key for key, (_, high, total) in counted.items() if high < total}


@pytest.mark.parametrize("variant", sorted(worlds.VARIANTS))
def test_the_lines_are_the_declared_ones(variant: str) -> None:
    called = declared(worlds.contract(variant), worlds.bundle())
    assert called == _EVERY
    stored = worlds.written(worlds.right_rows(0), variant)
    assert set(_engine(stored, variant)) == set(_second(stored, variant)) == _EVERY


@pytest.mark.parametrize("variant", sorted(worlds.VARIANTS))
@pytest.mark.parametrize("seed", SEEDS)
def test_right_rows_hold_every_date_and_pair_line(seed: int, variant: str) -> None:
    tables = worlds.right_rows(seed)
    assert _compare(tables, variant) == set()
    for low, high, total in _second(worlds.written(tables, variant), variant).values():
        assert low == high == total > 0


@pytest.mark.parametrize("breaks", [count for count in BREAKS if count])
@pytest.mark.parametrize("variant", sorted(worlds.VARIANTS))
@pytest.mark.parametrize("seed", SEEDS)
def test_broken_date_rows_are_counted_alike(seed: int, variant: str, breaks: int) -> None:
    _compare(worlds.broken(seed * 100 + breaks, worlds.right_rows(seed), breaks), variant)


@pytest.mark.parametrize("variant", sorted(worlds.VARIANTS))
def test_every_date_and_pair_line_is_broken_somewhere(variant: str) -> None:
    violated: Set[Tuple[str, str]] = set()
    for seed in range(16):
        violated |= _compare(worlds.broken(seed, worlds.right_rows(seed), 12), variant)
    assert violated == _EVERY


def _both(tables: Tables, key: Tuple[str, str]) -> Tuple[int, int]:
    """The rows one line covers: ``verify``'s count and the second count's."""
    stored = worlds.written(tables, "dates")
    return _engine(stored, "dates")[key][1], _second(stored, "dates")[key][2]


def test_a_row_without_an_end_is_not_covered_by_its_lifetime() -> None:
    tables = worlds.right_rows(0)
    covered, second = _both(tables, ("region", "lifetime:opened_on.closed_on"))
    assert covered == second < len(tables["region"])


def test_a_visit_without_a_day_is_not_covered() -> None:
    tables = worlds.right_rows(0)
    tables["visit"][0][list(worlds.TYPES["visit"]).index("visited_on")] = None
    covered, second = _both(tables, ("visit", "within:membership.visited_on"))
    assert covered == second == len(tables["visit"]) - 1


def test_the_midnight_after_a_date_end_is_outside_the_period() -> None:
    """A DATE end holds its whole day: the next midnight is the first instant after it."""
    tables = worlds.right_rows(0)
    member = list(worlds.TYPES["membership"])
    ended = next(row for row in tables["membership"] if row[member.index("ended_on")])
    stored = worlds.written(tables, "timestamps")
    visit = list(worlds.TYPES["visit"])
    row = next(row for row in stored["visit"] if row[visit.index("membership_id")] == ended[0])
    day = ended[member.index("ended_on")] + timedelta(days=1)
    row[visit.index("visited_on")] = f"{day.isoformat()}T00:00:00.000Z"
    key = ("visit", "within:membership.visited_on")
    assert key in _compare_written(stored, "timestamps")
    total = len(stored["visit"])
    assert _engine(stored, "timestamps")[key] == (total - 1, total)
