# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A rule that reads a hidden column is left out and named, and every other rule is scored.

The rows of a run hold no hidden column (ADR 0024 section 2). Here an ``item`` links to a ``box``,
and each has one: ``secret`` and ``sealed``. Which rules are left out does not depend on the rows.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Tuple

import pytest

from flux_engine.concordance.rule_shares import (
    RuleScores,
    RuleSource,
    score_rules,
    stored_rows,
    tables_needed,
)
from flux_engine.generator.rules import model_from_contract
from flux_engine.seam.counts import CountsEntry

pytestmark = pytest.mark.unit

HIDDEN = frozenset({("item", "secret"), ("box", "sealed")})
SECRET = (("item", "secret"),)
SEALED = (("box", "sealed"),)

ITEM = ["i_id", "i_box", "a", "b", "kind", "size"]
BOX = ["b_id", "b_size"]
ROWS = [
    ["i1", "b1", 1, 1, "x", 5],
    ["i2", "b2", 2, 2, "x", 7],
    ["i3", None, 3, 4, "y", 0],
]
BOXES = [["b1", 5], ["b2", 7]]


def _contract(
    invariants: List[Dict[str, Any]], *, hidden: bool, of: str = "item"
) -> Dict[str, Any]:
    """The contract as written, or with the hidden columns the plan reads the rules against."""
    rules = {"item": [], "box": [], of: invariants}
    item = [
        {"name": "i_id", "type": "STRING", "required": True},
        {"name": "i_box", "type": "STRING"},
        {"name": "a", "type": "INT"},
        {"name": "b", "type": "INT"},
        {"name": "kind", "type": "STRING"},
        {"name": "size", "type": "INT"},
    ]
    box = [
        {"name": "b_id", "type": "STRING", "required": True},
        {"name": "b_size", "type": "INT"},
    ]
    if hidden:
        item.append({"name": "secret", "type": "INT"})
        box.append({"name": "sealed", "type": "INT"})
    link = {
        "name": "box",
        "to": "box",
        "fromColumns": ["i_box"],
        "toColumns": ["b_id"],
        "cardinality": "many_to_one",
    }
    return {
        "fluidVersion": "0.7.7",
        "kind": "DataProduct",
        "id": "t.product",
        "exposes": [
            {
                "exposeId": "item",
                "contract": {"schema": item, "invariants": rules["item"]},
                "semantics": {
                    "entities": [{"name": "item", "type": "primary", "expr": "i_id"}],
                    "relationships": [link],
                },
            },
            {
                "exposeId": "box",
                "contract": {"schema": box, "invariants": rules["box"]},
                "semantics": {"entities": [{"name": "box", "type": "primary", "expr": "b_id"}]},
            },
        ],
    }


def _scored(
    invariants: List[Dict[str, Any]],
    *,
    hidden: bool = True,
    emit: Optional[Mapping[str, Any]] = None,
    of: str = "item",
    **source: Any,
) -> RuleScores:
    written = model_from_contract(_contract(invariants if not hidden else [], hidden=False, of=of))
    tables = {
        "item": stored_rows(written, "item", ITEM, ROWS),
        "box": stored_rows(written, "box", BOX, BOXES),
    }
    return score_rules(
        _contract(invariants, hidden=hidden, of=of),
        of,
        tables,
        RuleSource(extension=emit, hidden=HIDDEN if hidden else frozenset(), **source),
    )


def _shares(found: RuleScores) -> Dict[str, Tuple[int, int]]:
    return {share.rule_id: (share.holds.satisfied, share.holds.total) for share in found.shares}


#: Contract rules on a hidden column, each with the hidden columns that are named for it.
LEFT_OUT = {
    "a check": ({"check": "secret > 0"}, SECRET),
    "a check under a condition": ({"check": "a > 0", "when": "secret > 0"}, SECRET),
    "a check over a link": ({"check": "box.sealed > 0"}, SEALED),
    "a check of two": ({"check": "secret > box.sealed"}, SEALED + SECRET),
    "a derive that reads one": ({"derive": "a", "expr": "secret"}, SECRET),
    "a derive that sets one": ({"derive": "secret", "expr": "a"}, SECRET),
    "a dependency from one": ({"dependency": {"from": ["secret"], "to": ["kind"]}}, SECRET),
    "a dependency to one": ({"dependency": {"from": ["kind"], "to": ["secret"]}}, SECRET),
}


@pytest.mark.parametrize("name", sorted(LEFT_OUT))
def test_it_is_left_out_alone_and_named(name: str) -> None:
    body, columns = LEFT_OUT[name]
    found = _scored(
        [
            {"id": "before", "check": "a = b"},
            {"id": "on_hidden", **body},
            {"id": "z", "check": "a > 1"},
        ]
    )
    assert found.left_out == (("on_hidden", columns),)
    assert _shares(found) == {"before": (2, 3), "z": (2, 3)}


@pytest.mark.parametrize(
    "aggregate",
    [
        {"function": "max", "column": "secret"},
        {"function": "sum", "column": "size", "filter": "secret > 0"},
        {"function": "count", "filter": "secret > 0"},
    ],
)
def test_an_aggregate_over_a_hidden_column_of_the_children_is_left_out(
    aggregate: Dict[str, Any],
) -> None:
    """The box declares the rule and the item holds the hidden column, so the item is named.

    An aggregate is scored where the run lays the children out by ``counts``.
    """
    children = {"from": "item", "via": "box"}
    total = {"function": "sum", "column": "size", **children}
    found = _scored(
        [
            {"id": "total", "derive": "b_size", "aggregate": total},
            {"id": "on_hidden", "derive": "b_size", "aggregate": {**aggregate, **children}},
            {"id": "z", "check": "b_size > 5"},
        ],
        of="box",
        counted=frozenset({("item", "box")}),
    )
    assert found.left_out == (("on_hidden", SECRET),)
    assert _shares(found) == {"total": (2, 2), "z": (1, 2)}


def test_a_later_derive_is_left_out_with_the_condition_that_decides_its_rows() -> None:
    """Nobody can say which rows the second is to set, and one on another column is not asked."""
    first = {"id": "first", "derive": "a", "expr": "b", "when": "secret > 0"}
    second = {"id": "second", "derive": "a", "expr": "b"}
    other = {"id": "other", "derive": "size", "expr": "b"}
    found = _scored([first, second, other])
    assert found.left_out == (("first", SECRET), ("second", SECRET))
    assert _shares(found) == {"other": (0, 3)}


def test_an_earlier_derive_keeps_its_share() -> None:
    first = {"id": "first", "derive": "a", "expr": "b", "when": "a > 1"}
    second = {"id": "second", "derive": "a", "expr": "secret"}
    found = _scored([first, second])
    assert found.left_out == (("second", SECRET),)
    assert _shares(found)["first"] == (1, 2)


@pytest.mark.parametrize(
    "condition, left_out, shares",
    [
        ("a > 1", (), {"link:box": (1, 2), "sentinel:box.size": (1, 1)}),
        ("secret > 0", (("link:box", SECRET),), {"sentinel:box.size": (1, 1)}),
    ],
)
def test_a_conditional_link_is_left_out_and_its_sentinel_is_scored(
    condition: str, left_out: Any, shares: Dict[str, Tuple[int, int]]
) -> None:
    """The sentinel stands on the rows whose link reaches no row, whatever the copy reads."""
    found = _scored(
        [{"id": "copy", "derive": "size", "expr": "box.sealed"}],
        emit={"links": [{"relationship": "box", "when": condition, "sentinels": {"size": "0"}}]},
    )
    assert set(found.left_out) == {("copy", SEALED), *left_out}
    assert _shares(found) == shares


@pytest.mark.parametrize(
    "condition, left_out",
    [
        ("b_size > 5", ()),
        ("sealed > 5", ("counts:box.minChildren", "counts:box.parentWhen")),
    ],
)
def test_a_minimum_of_the_parents_a_hidden_column_admits_is_left_out(
    condition: str, left_out: Tuple[str, ...]
) -> None:
    entry = CountsEntry(emit="item", relationship="box", min_children=1, parent_when=condition)
    found = _scored([{"id": "z", "check": "a > 1"}], counts=(entry,))
    assert tuple(sorted(name for name, _ in found.left_out)) == left_out
    names = {"counts:box.minChildren", "counts:box.parentWhen"}
    assert names & set(_shares(found)) == names - set(left_out)
    assert _shares(found)["z"] == (2, 3)


def test_with_no_hidden_column_nothing_is_left_out() -> None:
    rules = [{"id": "pos", "check": "a > 1"}, {"id": "same", "derive": "a", "expr": "b"}]
    beside = [*rules, {"id": "on_hidden", "check": "secret > 0"}]
    plain = _scored(rules, hidden=False)
    assert plain.left_out == ()
    assert plain.shares == _scored(beside).shares


def test_a_check_of_the_bundle_is_left_out_as_a_contract_check_is() -> None:
    rules = [
        {
            "id": "on_hidden",
            "language": "flux-expr/3",
            "check": "secret > 0 AND kind || '-' = 'x-'",
        },
        {"id": "z", "language": "flux-expr/3", "check": "kind || '-' = 'x-'"},
    ]
    found = _scored([], emit={"rules": rules})
    assert found.left_out == (("on_hidden", SECRET),)
    assert _shares(found) == {"z": (2, 3)}


@pytest.mark.parametrize("kind", ["copies", "reported"])
def test_a_copy_is_left_out_whether_the_run_made_it_or_only_reports_it(kind: str) -> None:
    copies = (("box.size", "size", "box.sealed", None), ("box.b", "b", "box.b_size", None))
    found = _scored([], **{kind: copies})
    assert found.left_out == (("box.size", SEALED),)
    assert _shares(found) == {"box.b": (0, 2)}


def test_a_sentinel_after_a_condition_on_a_hidden_column_is_left_out() -> None:
    """The condition decides which rows the first rule sets, so nobody can say which are left."""
    first = {"id": "first", "derive": "size", "expr": "a", "when": "secret > 0"}
    copy = {"id": "copy", "derive": "size", "expr": "box.b_size"}
    found = _scored(
        [first, copy], emit={"links": [{"relationship": "box", "sentinels": {"size": "0"}}]}
    )
    assert found.left_out == (
        ("first", SECRET),
        ("copy", SECRET),
        ("sentinel:box.size", SECRET),
    )
    assert found.shares == ()


def test_a_sentinel_of_a_hidden_column_is_left_out() -> None:
    copy = {"id": "copy", "derive": "secret", "expr": "box.b_size"}
    found = _scored([copy], emit={"links": [{"relationship": "box", "sentinels": {"secret": "0"}}]})
    assert found.left_out == (("copy", SECRET), ("sentinel:box.secret", SECRET))


def test_the_tables_a_left_out_rule_names_are_needed() -> None:
    """Its links say which rows are whose, so a line that stays needs the rows they reach."""
    rules = [{"id": "copy", "derive": "size", "expr": "box.sealed"}]
    assert tables_needed(_contract(rules, hidden=True), "item") == {"item", "box"}
