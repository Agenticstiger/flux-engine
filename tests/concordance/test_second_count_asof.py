# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The date and link lines where an as-of link or a DATE against a TIMESTAMP decides them.

Each row of the world stands on one boundary. The numbers are stated here, and both ``verify`` and
the second count have to give them.
"""

from __future__ import annotations

import importlib
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.concordance.rule_shares import RuleSource, score_rules, stored_rows
from flux_engine.core.errors import get
from flux_engine.generator.rules import model_from_contract
from flux_engine.seam.asof import asof_entries_of
from flux_engine.seam.date_lines import contract_step
from flux_engine.seam.date_lines import date_lines as planned_lines
from flux_engine.seam.dates import read_lifetimes_block, read_within_block
from flux_engine.seam.history import history_entries_of
from flux_engine.stages._module_checks import _dated

from .second_count import date_lines, declared, link_lines, period_start_past_end
from .second_count import worlds_asof as worlds
from .test_second_count_rows import _load

duckdb = pytest.importorskip("duckdb")
#: Registers the error codes the readers below refuse with.
importlib.import_module("flux_engine.stages.verify")

pytestmark = pytest.mark.unit

Tables = Dict[str, List[List[Any]]]
Lines = Dict[Tuple[str, str], Tuple[int, int]]
_NAMESPACE = "com.agentics.flux/1"
_FORMS = ("lifetime:", "within:", "link:", "sentinel:", "asOf:")
_WITHIN_PLAN = ("purchase", "within:plan.ordered_on")
_SENTINEL = ("purchase", "sentinel:plan.plan_level")
#: ``verify``'s numbers over the rows of the world, as (satisfied, total).
_EXPECTED = {
    ("plan_version", "lifetime:sold_from.sold_to"): (2, 2),
    ("venue", "lifetime:opened_at.closed_at"): (1, 1),
    ("rental", "lifetime:from_on.to_on"): (4, 5),
    ("purchase", "asOf:plan.ordered_on"): (6, 8),
    ("purchase", "asOf:tariff.ordered_on"): (6, 8),
    _WITHIN_PLAN: (5, 6),
    _SENTINEL: (1, 2),
    ("event", "within:venue.held_on"): (3, 5),
    # One rental starts after the venue closed: ``verify`` holds it, the second count does not.
    ("rental", "within:venue.lifetime"): (3, 5),
}


def _engine(tables: Tables) -> Lines:
    """``verify``'s date and link lines, as (satisfied, total)."""
    contract, types = worlds.contract(), worlds.TYPES
    namespace = worlds.bundle()["extensions"][_NAMESPACE]
    emits, code = frozenset(types), get("FLX-3105")
    histories = tuple(
        found
        for entry in namespace["history"]
        for found in history_entries_of(
            {"history": {k: v for k, v in entry.items() if k != "emit"}}, entry["emit"]
        )
    )
    model = model_from_contract(contract, open_to=frozenset(h.emit for h in histories))
    stored = {n: stored_rows(model, n, list(types[n]), rows) for n, rows in tables.items()}
    links = {
        key: [e for e in namespace[key] if e["emit"] == "purchase"] for key in ("asOf", "links")
    }
    asof = asof_entries_of(links, "purchase")
    planned = planned_lines(
        read_lifetimes_block(namespace["lifetimes"], emits=emits, where="lifetimes", code=code),
        read_within_block(namespace["within"], emits=emits, where="within", code=code),
        contract_step(contract),
    )
    shares = []
    for expose in types:
        job = SimpleNamespace(
            asof=asof,
            histories=histories,
            generated=True,
            dates=tuple(line for line in planned if line.emit == expose),
        )
        shares += _dated(job, model, expose, stored)[0]
    source = RuleSource(extension=links, asof=asof, histories=histories)
    shares += score_rules(contract, "purchase", stored, source).shares
    return {
        (s.expose_id, s.rule_id): (s.holds.satisfied, s.holds.total)
        for s in shares
        if s.rule_id.startswith(_FORMS)
    }


def _second(tables: Tables) -> Tuple[Dict[Tuple[str, str], Tuple[int, int, int]], Dict[str, int]]:
    """The same lines from DuckDB, and the period lines' rows past their parent's end."""
    contract, bundle = worlds.contract(), worlds.bundle()
    con = _load(tables, worlds.TYPES)
    out, past = {}, {}
    for expose in worlds.TYPES:
        for count in (date_lines, link_lines):
            held = count(con, contract, bundle, expose)
            out.update({(expose, name): line for name, line in held.items()})
        past.update(period_start_past_end(con, contract, bundle, expose))
    return out, past


def _compare(tables: Tables) -> Lines:
    """Compare every line over *tables*, and give ``verify``'s numbers."""
    (counted, past), lines = _second(tables), _engine(tables)
    assert sorted(counted) == sorted(lines)
    for key, (low, high, total) in counted.items():
        extra = past.get(key[1], 0)
        assert lines[key] == (low + extra, total) and low == high, (key, lines[key], counted[key])
    return lines


def test_every_boundary_row_is_counted_alike() -> None:
    lines = {line for line in declared(worlds.contract(), worlds.bundle())}
    assert {line for line in lines if line[1].startswith(_FORMS)} == set(_EXPECTED)
    assert _compare(worlds.rows()) == _EXPECTED
    assert _second(worlds.rows())[1] == {"within:venue.lifetime": 1}


def test_a_sentinel_with_no_row_left_to_it_covers_none() -> None:
    assert _compare(worlds.rows(purchases={1, 2, 3, 4}))[_SENTINEL] == (0, 0)


def test_a_date_within_an_as_of_link_that_finds_no_version_has_no_line() -> None:
    lines = _compare(worlds.rows(purchases={5, 6}))
    assert _WITHIN_PLAN not in lines and lines[_SENTINEL] == (1, 2)
