# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What ``verify`` counts for row rules and relationships, counted a second time in DuckDB.

The second count (``second_count/``) is written from the specification alone. Here both read the
same random rows, right ones and broken ones, and must name the same lines, the same numbers and,
where a rule reads one row at a time, the same rows.

A form is compared only where a world here or a bundle of the run test has a rule of it. No rule
in them reads a parent that has versions or a path over two relationships, uses ``previous``, or
compares timestamps. A run writes no ``DOUBLE`` (KERNEL-SPEC section 9), so no world holds one.
"""

from __future__ import annotations

import copy
import os
import random
from typing import Any, Dict, List, Set, Tuple

import pytest

from flux_engine.concordance.decoded import DecodedRows
from flux_engine.concordance.integrity import (
    key_columns,
    link_integrity,
    link_integrity_columns,
    unique_key,
)
from flux_engine.concordance.rule_shares import RuleSource, rule_shares, score_rules, stored_rows
from flux_engine.generator.rules import model_from_contract
from flux_engine.seam.keys import compile_keys

from .second_count import (
    check_rows,
    copy_rows,
    declared,
    dependency_rows,
    derive_rows,
    not_scored,
    relationship_checks,
    worlds,
)
from .second_count import unique_key as second_unique_key
from .second_count.sql_rows import relationships

duckdb = pytest.importorskip("duckdb")

pytestmark = pytest.mark.unit

#: A pull request reads a few fixed seeds. The nightly tier sets ``FLUX_SECOND_COUNT=full`` and
#: reads a hundred, starting from the night's own seed.
_ASKED = os.environ.get("FLUX_SECOND_COUNT", "")
if _ASKED not in ("", "full"):
    raise ValueError("FLUX_SECOND_COUNT is 'full' or unset")
_FULL = _ASKED == "full"
_FIRST = int(os.environ.get("FLUX_ACCURACY_SEED", "0")) % 1_000_000 if _FULL else 0
SEEDS = range(_FIRST, _FIRST + (100 if _FULL else 4))
BREAKS = (0, 1, 3, 12)


def _load(tables: Dict[str, List[List[Any]]], types: Any = worlds.TYPES) -> Any:
    con = duckdb.connect()
    for name, columns in types.items():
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


def _second(con: Any, expose: str, only: Any = None) -> Dict[str, Any]:
    """The same lines, counted in DuckDB: the rows each covers and the rows that violate it."""
    out = {}
    rules = _declared_rules(expose)
    for place, rule in enumerate(rules):
        if only is not None and rule["id"] not in only:
            continue
        if "dependency" in rule:
            out[rule["id"]] = dependency_rows(con, expose, rule, worlds.CONTRACT)
        elif "derive" in rule:
            earlier = [item for item in rules[:place] if item.get("derive") == rule["derive"]]
            out[rule["id"]] = derive_rows(con, expose, rule, worlds.CONTRACT, earlier=earlier)
        else:
            out[rule["id"]] = check_rows(con, expose, rule, worlds.CONTRACT)
    if expose == "loan" and only is None:
        out.update(_copies(con, worlds.CONTRACT))
    return out


def _copies(con: Any, contract: Dict[str, Any]) -> Dict[str, Any]:
    """The two copies of ``loan``: a shared column and a shared attribute."""
    return {
        "member.joined": copy_rows(con, "loan", "joined", ["member"], contract),
        "wing": copy_rows(con, "loan", ("branch", "wing"), ["shelf"], contract),
    }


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
    every |= {name for name, *_ in worlds.COPIES}
    assert violated == every


@pytest.mark.parametrize("window", sorted(worlds.WINDOWS))
@pytest.mark.parametrize("seed", SEEDS)
def test_a_window_is_counted_alike(seed: int, window: str) -> None:
    """Over keys that reach a member only: what a window makes of other keys is not settled."""
    rng = random.Random(seed)
    tables = worlds.right_rows(seed)
    columns = list(worlds.TYPES["loan"])
    worlds.fill_window(tables["loan"], window)
    for row in rng.sample(tables["loan"], 8):
        row[columns.index("turn")] = rng.randrange(8)
    for row in rng.sample(tables["loan"], 4):
        row[columns.index("member_id")] = rng.randrange(6)
    # Stored in another order than any window sorts by, so the sort itself is compared.
    rng.shuffle(tables["loan"])
    rule = worlds.window_rule(window)
    model = model_from_contract(worlds.CONTRACT)
    stored = {
        name: stored_rows(model, name, list(worlds.TYPES[name]), rows)
        for name, rows in tables.items()
    }
    source = RuleSource(extension={"rules": [rule]})
    found = rule_shares(worlds.CONTRACT, "loan", stored, source)
    (held,) = [share.holds for share in found if share.rule_id == rule["id"]]
    covered, violating = derive_rows(_load(tables), "loan", rule, worlds.CONTRACT)
    assert 0 < len(violating) < len(covered)
    assert (held.satisfied, held.total) == (len(covered) - len(violating), len(covered))


def _links(child: str) -> Any:
    """The engine's relationships of *child*, which are the contract's own."""
    links = compile_keys(worlds.CONTRACT).expose(child).relationships
    declared_names = [item["name"] for item in relationships(worlds.CONTRACT, child)]
    assert sorted(link.name for link in links) == sorted(declared_names) != []
    return links


def _relationship(tables: Dict[str, List[List[Any]]], child: str) -> Set[Tuple[str, str, str]]:
    """Compare *child*'s relationships over *tables*, and give the checks that do not hold.

    ``verify`` counts over decoded columns and falls back to the rows; both are held to DuckDB.
    """
    con = _load(tables)
    failed: Set[Tuple[str, str, str]] = set()
    for link in _links(child):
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
        failed |= {
            (child, link.name, name) for name, (held, total) in counted.items() if held < total
        }
    return failed


@pytest.mark.parametrize("child", ["card", "loan"])
@pytest.mark.parametrize("breaks", BREAKS)
@pytest.mark.parametrize("seed", SEEDS)
def test_relationships_are_counted_alike(seed: int, breaks: int, child: str) -> None:
    _relationship(worlds.broken(seed * 100 + breaks, worlds.right_rows(seed), breaks), child)


def test_every_relationship_check_is_broken_somewhere() -> None:
    """A repeated parent key has its own test below."""
    failed: Set[Tuple[str, str, str]] = set()
    for seed in range(16):
        tables = worlds.broken(seed, worlds.right_rows(seed), 40)
        failed |= _relationship(tables, "card") | _relationship(tables, "loan")
    assert failed == {
        ("card", "member", "found"),
        ("card", "member", "nulls"),
        ("card", "member", "oneToOne"),
        ("loan", "member", "found"),
        ("loan", "shelf", "found"),
    }


@pytest.mark.parametrize("child", ["card", "loan"])
def test_a_repeated_parent_key_is_not_whole(child: str) -> None:
    """How many rows a repeated parent key counts is not settled; that it is not whole is."""
    for link in _links(child):
        tables = worlds.right_rows(0)
        columns = list(worlds.TYPES[link.target])
        first, second = tables[link.target][0], tables[link.target][1]
        for column in link.to_columns:
            second[columns.index(column)] = first[columns.index(column)]
        counted, undecided = relationship_checks(_load(tables), worlds.CONTRACT, child, link.name)
        assert set(undecided) == {"unique"}, link.name
        sides = [
            key_columns(DecodedRows(list(worlds.TYPES[n]), tables[n]), keys, worlds.spelled(n))
            for n, keys in ((child, link.from_columns), (link.target, link.to_columns))
        ]
        by_rows = link_integrity(
            link,
            list(worlds.TYPES[child]),
            tables[child],
            columns,
            tables[link.target],
        )
        for found in (link_integrity_columns(link, *sides), by_rows):
            shares = {name: (held.satisfied, held.total) for name, held in found.checks}
            del shares["unique"]
            assert shares == counted, link.name
            held = dict(found.checks)["unique"]
            total = len(tables[link.target])
            # Rows whose key is their own, or keys over rows: either reading.
            assert held.total == total and total - 2 <= held.satisfied < total, link.name


@pytest.mark.parametrize("repeated", [False, True])
@pytest.mark.parametrize(
    "name, key",
    [
        ("member", ("id",)),
        ("card", ("card_id",)),
        ("loan", ("loan_id",)),
        ("shelf", ("number", "room")),
    ],
)
def test_a_key_is_unique_in_both_counts_or_in_neither(name: str, key: Any, repeated: bool) -> None:
    columns = list(worlds.TYPES[name])
    tables = worlds.right_rows(0)
    rows = tables[name]
    if repeated:
        for column in key:
            rows[1][columns.index(column)] = rows[0][columns.index(column)]
    # Two rows without the whole key: neither is counted, and they do not repeat each other.
    for row in rows[2:4]:
        row[columns.index(key[0])] = None
    total = len(rows) - 2
    holds = unique_key(DecodedRows(columns, rows), list(key), worlds.spelled(name))
    second = second_unique_key(_load(tables), name, key)
    assert holds.total == total
    if repeated:
        assert second == (0, 1) and total - 2 <= holds.satisfied < total
    else:
        assert second == (1, 1) and holds.satisfied == total


#: Rules that read ``wear``, a column the contract does not declare and the bundle hides.
_HIDDEN_RULES = [
    {"id": "worn_within_days", "check": "days <= wear"},
    {"id": "worn_term", "derive": "term", "expr": "'worn'", "when": "wear > 3"},
    {"id": "term_after_worn", "derive": "term", "expr": "'short'"},
    {"id": "city_of_wear", "dependency": {"from": ["wear"], "to": ["city"]}},
]


@pytest.mark.parametrize("seed", range(4))
def test_the_rules_beside_a_hidden_column_are_counted_alike(seed: int) -> None:
    """``verify`` leaves out the rules that read a hidden column and scores the others."""
    tables = worlds.broken(seed, worlds.right_rows(seed), 12)
    contract = copy.deepcopy(worlds.CONTRACT)
    (loan,) = [item for item in contract["exposes"] if item["exposeId"] == "loan"]
    loan["contract"]["invariants"] = [*_HIDDEN_RULES, *worlds.RULES]
    bundle = copy.deepcopy(worlds.BUNDLE)
    bundle["extensions"]["com.agentics.flux/1"]["emits"]["loan"]["hiddenColumns"] = [
        {"name": "wear", "type": "INT"}
    ]
    # ``verify`` reads the rules against the contract the plan read them against, which holds
    # the hidden column; the run's rows do not.
    planned = copy.deepcopy(contract)
    (held,) = [item for item in planned["exposes"] if item["exposeId"] == "loan"]
    held["contract"]["schema"].append({"name": "wear", "type": "INT"})
    model = model_from_contract(planned)
    stored = {
        name: stored_rows(model, name, list(worlds.TYPES[name]), rows)
        for name, rows in tables.items()
    }
    source = RuleSource(
        counted=worlds.COUNTED, copies=worlds.COPIES, hidden=frozenset({("loan", "wear")})
    )
    found = score_rules(planned, "loan", stored, source)
    shares = {share.rule_id: share.holds for share in found.shares}
    lines = declared(contract, bundle)
    assert {rule for expose, rule in lines if expose == "loan"} == set(shares)

    con = _load(tables)
    rules = loan["contract"]["invariants"]
    counted = {}
    for place, rule in enumerate(rules):
        if rule["id"] not in shares:
            continue
        if "dependency" in rule:
            counted[rule["id"]] = dependency_rows(con, "loan", rule, contract)
        elif "derive" in rule:
            earlier = [item for item in rules[:place] if item.get("derive") == rule["derive"]]
            counted[rule["id"]] = derive_rows(con, "loan", rule, contract, earlier=earlier)
        else:
            counted[rule["id"]] = check_rows(con, "loan", rule, contract)
    counted.update(_copies(con, contract))
    assert set(counted) == set(shares)
    for name, (covered, violating) in counted.items():
        expected = (len(covered) - len(violating), len(covered))
        assert (shares[name].satisfied, shares[name].total) == expected, name

    left = {rule: [column for _, column in columns] for rule, columns in found.left_out}
    # A ``derive`` of ``term`` after ``worn_term`` reads no hidden column of its own, and is left
    # out because that rule's condition reads one. The second count does not say which columns
    # such a line lists, so they are stated here.
    after = {"term_after_worn", "term_in_the_north", "term_of_loan"}
    assert set(left) == {rule["id"] for rule in _HIDDEN_RULES} | after
    assert {rule: left[rule] for rule in after} == {rule: ["wear"] for rule in after}
    listed = {rule: list(columns) for (_, rule), columns in not_scored(contract, bundle).items()}
    assert listed == {rule: columns for rule, columns in left.items() if rule not in after}
