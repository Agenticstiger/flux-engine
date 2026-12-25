# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A rule that reads a hidden table is left out and named, and every other rule is scored.

A run holds no rows of a hidden table (ADR 0024 section 3). Here a ``line`` links to an ``invoice``, that
to a ``channel`` and that to a ``region``. One table is hidden at a time and its rows are not handed
over, as for a run. Scored without them, each of these rules would get a share that says nothing.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Sequence, Tuple

import pytest

from flux_engine.concordance.rule_shares import (
    RuleScores,
    RuleSource,
    score_rules,
    tables_needed,
)

pytestmark = pytest.mark.unit

ROWS: Dict[str, List[Dict[str, Any]]] = {
    "region": [{"region_id": 1, "name": "north"}],
    "channel": [{"channel_id": 1, "region_id": 1, "kind": "shop"}],
    "invoice": [{"invoice_id": 1, "channel_id": 1, "lines": 1, "place": "north"}],
    "line": [{"line_id": 1, "invoice_id": 1, "amount": 5}],
}
COLUMNS = {
    "region": [("region_id", "INT"), ("name", "STRING")],
    "channel": [("channel_id", "INT"), ("region_id", "INT"), ("kind", "STRING")],
    "invoice": [
        ("invoice_id", "INT"),
        ("channel_id", "INT"),
        ("lines", "INT"),
        ("place", "STRING"),
    ],
    "line": [("line_id", "INT"), ("invoice_id", "INT"), ("amount", "INT")],
}
PARENTS = {"channel": "region", "invoice": "channel", "line": "invoice"}


def _expose(name: str) -> Dict[str, Any]:
    links = [
        {
            "name": parent,
            "to": parent,
            "fromColumns": [f"{parent}_id"],
            "toColumns": [f"{parent}_id"],
            "cardinality": "many_to_one",
        }
        for child, parent in PARENTS.items()
        if child == name
    ]
    return {
        "exposeId": name,
        "kind": "table",
        "contract": {"schema": [{"name": n, "type": t} for n, t in COLUMNS[name]]},
        "semantics": {
            "entities": [{"name": name, "type": "primary", "expr": f"{name}_id"}],
            "relationships": links,
        },
    }


OWN = {"id": "own", "check": "lines = 1"}


def _contract(rules: Sequence[Mapping[str, Any]] = ()) -> Dict[str, Any]:
    """The contract, whose invoice has *rules* and one of its own columns alone."""
    exposes = [_expose(name) for name in COLUMNS]
    (invoice,) = [each for each in exposes if each["exposeId"] == "invoice"]
    invoice["contract"]["invariants"] = [*rules, OWN]
    return {"fluidVersion": "0.7.7", "kind": "DataProduct", "id": "t.product", "exposes": exposes}


def _scored(
    table: str,
    rules: Sequence[Mapping[str, Any]] = (),
    own: Sequence[Mapping[str, Any]] = (),
    links: Sequence[Mapping[str, Any]] = (),
    **source: Any,
) -> RuleScores:
    """The invoice's scores beside the hidden *table*, with *rules* in the contract and *own* in the bundle."""
    contract = _contract(rules)
    extension = {
        "rules": [{"language": "flux-expr/2", **rule} for rule in own],
        "links": list(links),
    }
    held = {name: rows for name, rows in ROWS.items() if name != table}
    if rules or own:
        assert table in tables_needed(contract, "invoice", extension)
    given = RuleSource(extension=extension, hidden_tables=frozenset({table}), **source)
    return score_rules(contract, "invoice", held, given)


def _shares(found: RuleScores) -> Dict[str, Tuple[int, int]]:
    return {share.rule_id: (share.holds.satisfied, share.holds.total) for share in found.shares}


#: A rule of the bundle for the invoice, and the table that is hidden.
READS = {
    "the end of a path of two": ("channel.region.name = 'north'", "region"),
    "the middle of a path of two": ("channel.region.name = 'north'", "channel"),
    "a sum": ("SUM(CHILDREN.line, amount) = 5", "line"),
    "a count, which reads no column": ("COUNT(CHILDREN.line) = 0", "line"),
    "a count beside a column": ("lines = 1 OR COUNT(CHILDREN.line) > 0", "line"),
    "the middle of a path inside a summary": (
        "MAX(CHILDREN.line, link.invoice.channel.region.name) IS NULL",
        "channel",
    ),
    "the rows a path inside a summary starts from": (
        "MAX(CHILDREN.line, link.invoice.channel.region.name) IS NULL",
        "line",
    ),
}


@pytest.mark.parametrize("name", sorted(READS))
def test_it_is_left_out_alone_and_named(name: str) -> None:
    text, hidden = READS[name]
    found = _scored(hidden, own=[{"id": "reads", "check": text}])
    assert found.left_out == (("reads", ((hidden, None),)),)
    assert _shares(found) == {"own": (1, 1)}


def test_a_rule_of_the_contract_is_left_out_as_one_of_the_bundle_is() -> None:
    found = _scored("channel", [{"id": "reads", "check": "channel.region_id = 1"}])
    assert found.left_out == (("reads", (("channel", None),)),)
    assert _shares(found) == {"own": (1, 1)}


def test_a_later_derive_is_left_out_with_the_condition_that_decides_its_rows() -> None:
    """The second rule reads no other table: which rows are left to it is the first one's condition."""
    first = {"id": "first", "derive": "place", "expr": "'x'", "when": "channel.region_id = 2"}
    second = {"id": "second", "derive": "place", "expr": "'north'"}
    named = (("channel", None),)
    found = _scored("channel", [first, second])
    assert found.left_out == (("first", named), ("second", named))
    assert _shares(found) == {"own": (1, 1)}


@pytest.mark.parametrize("kind", ["copies", "reported"])
def test_a_copy_is_left_out_whether_the_run_made_it_or_only_reports_it(kind: str) -> None:
    copy = ("channel.region.name", "place", "channel.region.name", "flux-expr/2")
    found = _scored("region", **{kind: (copy,)})
    assert found.left_out == (("channel.region.name", (("region", None),)),)
    assert _shares(found) == {"own": (1, 1)}


def test_a_sentinel_is_left_out_with_its_copy_and_after_a_condition_on_the_table() -> None:
    """Its rows are those the path reaches none from, and the condition decides which are left to it."""
    link = {"relationship": "channel", "sentinels": {"place": "none"}}
    first = {"id": "first", "derive": "place", "expr": "'x'", "when": "channel.region_id = 2"}
    copy = {"id": "copy", "derive": "place", "expr": "channel.kind"}
    for rules in ([copy], [first, copy]):
        found = _scored("channel", rules, links=[link])
        names = [*(rule["id"] for rule in rules), "sentinel:channel.place"]
        assert found.left_out == tuple((name, (("channel", None),)) for name in names)
        assert _shares(found) == {"own": (1, 1)}


def test_a_hidden_column_of_another_table_is_named_beside_the_hidden_table() -> None:
    check = {"id": "reads", "check": "lines > channel.region_id"}
    found = _scored("channel", [check], hidden=frozenset({("invoice", "lines"), ("channel", "x")}))
    named = (("channel", None), ("invoice", "lines"))
    assert found.left_out == (("reads", named), ("own", (("invoice", "lines"),)))
