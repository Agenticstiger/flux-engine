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

from flux_engine.concordance.decoded import DecodedRows
from flux_engine.concordance.integrity import (
    key_columns,
    link_integrity,
    link_integrity_columns,
    unique_key,
)
from flux_engine.concordance.rule_shares import RuleSource, rule_shares, stored_rows
from flux_engine.generator.rules import model_from_contract
from flux_engine.seam.keys import compile_keys

from .second_count import (
    check_rows,
    copy_rows,
    declared,
    dependency_rows,
    derive_rows,
    relationship_checks,
    worlds,
)
from .second_count import unique_key as second_unique_key

duckdb = pytest.importorskip("duckdb")

pytestmark = pytest.mark.unit

SEEDS = range(4)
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
    source = RuleSource(
        extension=extension,
        counted=worlds.COUNTED,
        copies=worlds.COPIES if expose == "loan" else (),
    )
    found = rule_shares(worlds.CONTRACT, expose, stored, source)
    return {share.rule_id: share for share in found}


def _second(con: Any, expose: str) -> Dict[str, Any]:
    """The same lines, counted in DuckDB: the rows each covers and the rows that violate it."""
    out = {}
    rules = _declared_rules(expose)
    for place, rule in enumerate(rules):
        if "dependency" in rule:
            out[rule["id"]] = dependency_rows(con, expose, rule, worlds.CONTRACT)
        elif "derive" in rule:
            earlier = [item for item in rules[:place] if item.get("derive") == rule["derive"]]
            out[rule["id"]] = derive_rows(con, expose, rule, worlds.CONTRACT, earlier=earlier)
        else:
            out[rule["id"]] = check_rows(con, expose, rule, worlds.CONTRACT)
    if expose == "loan":
        out["member.joined"] = copy_rows(con, expose, "joined", ["member"], worlds.CONTRACT)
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
        dependencies = {rule["id"] for rule in _declared_rules(expose) if "dependency" in rule}
        for name, (covered, violating) in counted.items():
            holds = lines[name].holds
            assert (holds.satisfied, holds.total) == (
                len(covered) - len(violating),
                len(covered),
            ), name
            if violating:
                violated.add(name)
            if name in dependencies:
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
    for seed in range(16):
        violated |= _compare(worlds.broken(seed, worlds.right_rows(seed), 40))
    every = {rule["id"] for expose in worlds.TYPES for rule in _declared_rules(expose)}
    every.add("member.joined")
    assert violated == every


def _relationship(tables: Dict[str, List[List[Any]]], child: str) -> Set[str]:
    """Compare *child*'s relationships over *tables*, and give the checks that do not hold.

    ``verify`` counts over decoded columns and falls back to the rows; both are held to DuckDB.
    """
    con = _load(tables)
    failed: Set[str] = set()
    for link in compile_keys(worlds.CONTRACT).expose(child).relationships:
        sides = [(child, link.from_columns), (link.target, link.to_columns)]
        columns = [
            key_columns(
                DecodedRows(list(worlds.TYPES[name]), tables[name]), keys, worlds.spelled(name)
            )
            for name, keys in sides
        ]
        decoded = link_integrity_columns(link, *columns)
        assert decoded is not None, link.name
        by_rows = link_integrity(
            link,
            list(worlds.TYPES[child]),
            tables[child],
            list(worlds.TYPES[link.target]),
            tables[link.target],
        )
        counted, undecided = relationship_checks(con, worlds.CONTRACT, child, link.name)
        assert not undecided, link.name
        for found in (decoded, by_rows):
            shares = {name: (held.satisfied, held.total) for name, held in found.checks}
            assert shares == counted, link.name
        failed |= {name for name, (held, total) in counted.items() if held < total}
    return failed


@pytest.mark.parametrize("child", ["card", "loan"])
@pytest.mark.parametrize("breaks", BREAKS)
@pytest.mark.parametrize("seed", SEEDS)
def test_relationships_are_counted_alike(seed: int, breaks: int, child: str) -> None:
    _relationship(worlds.broken(seed * 100 + breaks, worlds.right_rows(seed), breaks), child)


def test_every_relationship_check_is_broken_somewhere() -> None:
    """A repeated parent key is left out: the specification does not say what it counts."""
    failed: Set[str] = set()
    for seed in range(16):
        tables = worlds.broken(seed, worlds.right_rows(seed), 12)
        failed |= _relationship(tables, "card") | _relationship(tables, "loan")
    assert failed == {"found", "nulls", "oneToOne"}


@pytest.mark.parametrize(
    "name, key",
    [
        ("member", ("id",)),
        ("card", ("card_id",)),
        ("loan", ("loan_id",)),
        ("shelf", ("number", "room")),
    ],
)
def test_a_key_is_unique_in_both_counts_or_in_neither(name: str, key: Any) -> None:
    columns = list(worlds.TYPES[name])
    tables = worlds.right_rows(0)
    for repeated in (False, True):
        if repeated:
            for column in key:
                tables[name][1][columns.index(column)] = tables[name][0][columns.index(column)]
        holds = unique_key(DecodedRows(columns, tables[name]), list(key), worlds.spelled(name))
        second = second_unique_key(_load(tables), name, key)
        assert (holds.satisfied == holds.total) == (second == (1, 1)) == (not repeated)
