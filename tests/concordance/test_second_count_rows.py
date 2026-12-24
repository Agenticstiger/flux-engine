# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What ``verify`` counts for row rules and relationships, counted a second time in DuckDB.

The second count (``second_count/``) is written from the specification alone. Here both read the
same random rows, right ones and broken ones, and must name the same lines, the same numbers and,
where a rule reads one row at a time, the same rows.
"""

from __future__ import annotations

from typing import Any, Dict, List, Set

import pytest

from flux_engine.concordance.integrity import link_integrity, unique_key
from flux_engine.concordance.rule_shares import RuleSource, rule_shares, stored_rows
from flux_engine.generator.rules import model_from_contract
from flux_engine.seam.keys import compile_keys

from .second_count import (
    check_rows,
    declared,
    dependency_rows,
    derive_rows,
    relationship_checks,
    worlds,
)
from .second_count import unique_key as second_unique_key

duckdb = pytest.importorskip("duckdb")

pytestmark = pytest.mark.unit

SEEDS = range(6)
BREAKS = (0, 1, 3, 12)


def _load(tables: Dict[str, List[List[Any]]]) -> Any:
    con = duckdb.connect()
    for name, columns in worlds.TYPES.items():
        named = ", ".join(f'"{column}" {kind}' for column, kind in columns.items())
        con.execute(f'CREATE TABLE "{name}" (_row INTEGER, {named})')
        marks = ", ".join("?" * (len(columns) + 1))
        con.executemany(
            f'INSERT INTO "{name}" VALUES ({marks})',
            [[number, *row] for number, row in enumerate(tables[name])],
        )
    return con


def _declared_rules(expose: str) -> List[Dict[str, Any]]:
    """The contract's rules of *expose*, then the bundle's."""
    (found,) = [item for item in worlds.CONTRACT["exposes"] if item["exposeId"] == expose]
    emits = worlds.BUNDLE["extensions"]["com.agentics.flux/1"]["emits"]
    return [*found["contract"]["invariants"], *emits.get(expose, {}).get("rules", [])]


def _verify_lines(
    tables: Dict[str, List[List[Any]]], expose: str, rows: List[List[Any]]
) -> Dict[str, Any]:
    """The lines ``verify`` counts for *expose*, over *rows* beside the other tables."""
    model = model_from_contract(worlds.CONTRACT)
    stored = {
        name: stored_rows(model, name, list(worlds.TYPES[name]), held)
        for name, held in {**tables, expose: rows}.items()
    }
    extension = worlds.BUNDLE["extensions"]["com.agentics.flux/1"]["emits"].get(expose)
    source = RuleSource(extension=extension, counted=worlds.COUNTED)
    found = rule_shares(worlds.CONTRACT, expose, stored, source)
    return {share.rule_id: share for share in found}


def _second(con: Any, expose: str) -> Dict[str, Any]:
    """The same lines, counted in DuckDB: the rows each covers and the rows that violate it."""
    out = {}
    for rule in _declared_rules(expose):
        count = (
            dependency_rows
            if "dependency" in rule
            else derive_rows if "derive" in rule else check_rows
        )
        out[rule["id"]] = count(con, expose, rule, worlds.CONTRACT)
    return out


def _compare(tables: Dict[str, List[List[Any]]]) -> Set[str]:
    """Compare every line over *tables*, and give the rules that some row violates."""
    con = _load(tables)
    named = set()
    violated = set()
    for expose, rows in tables.items():
        counted, lines = _second(con, expose), _verify_lines(tables, expose, rows)
        named |= {(expose, name) for name in lines}
        assert set(counted) == set(lines), expose
        for name, (covered, violating) in counted.items():
            holds = lines[name].holds
            assert (holds.satisfied, holds.total) == (
                len(covered) - len(violating),
                len(covered),
            ), name
            if violating:
                violated.add(name)
            if name not in worlds.ROW_RULES:
                continue
            bad = [rows[number] for number in violating]
            good = [row for number, row in enumerate(rows) if number not in violating]
            if bad:
                alone = _verify_lines(tables, expose, bad)[name].holds
                assert (alone.satisfied, alone.total) == (0, len(bad)), name
            if good:
                rest = _verify_lines(tables, expose, good)[name].holds
                assert rest.satisfied == rest.total == len(covered) - len(violating), name
    assert set(declared(worlds.CONTRACT, worlds.BUNDLE)) == named
    return violated


@pytest.mark.parametrize("seed", SEEDS)
def test_right_rows_hold_every_line_in_both_counts(seed: int) -> None:
    assert _compare(worlds.right_rows(seed)) == set()


@pytest.mark.parametrize("breaks", [count for count in BREAKS if count])
@pytest.mark.parametrize("seed", SEEDS)
def test_broken_rows_are_counted_alike(seed: int, breaks: int) -> None:
    _compare(worlds.broken(seed * 100 + breaks, worlds.right_rows(seed), breaks))


def test_every_rule_is_broken_somewhere() -> None:
    """Without this, a rule no break reaches would pass the comparison over right rows alone."""
    violated: Set[str] = set()
    for seed in range(20):
        violated |= _compare(worlds.broken(seed, worlds.right_rows(seed), 12))
    every = {rule["id"] for expose in worlds.TYPES for rule in _declared_rules(expose)}
    assert violated == every


def _relationship(tables: Dict[str, List[List[Any]]], child: str) -> Set[str]:
    """Compare one relationship's checks over *tables*, and give the checks that do not hold."""
    (link,) = compile_keys(worlds.CONTRACT).expose(child).relationships
    lines = dict(
        link_integrity(
            link,
            list(worlds.TYPES[child]),
            tables[child],
            list(worlds.TYPES["member"]),
            tables["member"],
        ).checks
    )
    counted, undecided = relationship_checks(_load(tables), worlds.CONTRACT, child, "member")
    assert not undecided
    assert {name: (holds.satisfied, holds.total) for name, holds in lines.items()} == counted
    return {name for name, (held, total) in counted.items() if held < total}


@pytest.mark.parametrize("child", ["card", "loan"])
@pytest.mark.parametrize("breaks", BREAKS)
@pytest.mark.parametrize("seed", SEEDS)
def test_relationships_are_counted_alike(seed: int, breaks: int, child: str) -> None:
    _relationship(worlds.broken(seed * 100 + breaks, worlds.right_rows(seed), breaks), child)


def test_every_relationship_check_is_broken_somewhere() -> None:
    """A repeated parent key is left out: the specification does not say what it counts."""
    failed: Set[str] = set()
    for seed in range(20):
        tables = worlds.broken(seed, worlds.right_rows(seed), 12)
        failed |= _relationship(tables, "card") | _relationship(tables, "loan")
    assert failed == {"found", "nulls", "oneToOne"}


@pytest.mark.parametrize("name", ["member", "card", "loan"])
def test_a_key_is_unique_in_both_counts_or_in_neither(name: str) -> None:
    types = {column: kind for column, kind in worlds.TYPES[name].items()}
    key = next(iter(types))
    tables = worlds.right_rows(0)
    for repeated in (False, True):
        if repeated:
            tables[name][1][0] = tables[name][0][0]
        rows = [dict(zip(types, row, strict=True)) for row in tables[name]]
        holds = unique_key(rows, [key], types)
        second = second_unique_key(_load(tables), name, (key,))
        assert (holds.satisfied == holds.total) == (second == (1, 1)) == (not repeated)
