# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""On a column with several ``derive`` rules and a sentinel, each row is counted in exactly one line.

The first rule in declared order that covers a row sets the column (EXPR-SPEC-2 section 6), so the row
is that rule's, or the sentinel's when the rule is the sentinel's copy and the row's link reaches no
row. A row in two lines fails a right run, and a row in none passes a wrong one.

Every order of one to three rules is tried over every pairing of a link and an amount. The owner of a
row and the value it holds are worked out here, from the rules as Python functions, and never read
from the engine. Then each row in turn is given a value no rule writes, and its owner's line alone
has to notice.
"""

from __future__ import annotations

from itertools import permutations
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

import pytest
import yaml

from flux_engine.concordance.rule_shares import RuleSource, rule_shares, stored_rows
from flux_engine.generator.rules import model_from_contract
from tests.stages.test_shared_columns_run import _CONTRACT_TEXT

SENTINEL_LINE = "sentinel:account.a_score"
#: A value no rule below writes and no account holds.
WRONG = 77

#: The accounts by key, with their scores: one is unknown.
SCORES: Dict[str, Optional[int]] = {"a": 40, "b": None}
LINKS = (None, "a", "b")
AMOUNTS = (None, 50, 150, 300)
ROWS = [(link, amount) for link in LINKS for amount in AMOUNTS]


class Rule(NamedTuple):
    """One contract rule, as the contract writes it and as this test reads it."""

    text: str
    value: Callable[[Optional[str]], Optional[int]]
    when: Optional[str] = None
    covers: Callable[[Optional[int]], bool] = lambda amount: True
    #: Whether its whole text is the path, so that the sentinel is its value where no row is reached.
    copy: bool = False


def _score(link: Optional[str]) -> Optional[int]:
    return None if link is None else SCORES[link]


def _score_or_nine(link: Optional[str]) -> int:
    score = _score(link)
    return 9 if score is None else score


SMALL: Dict[str, Any] = {
    "when": "i_amount <= 100",
    "covers": lambda amount: amount is not None and amount <= 100,
}
LARGE: Dict[str, Any] = {
    "when": "i_amount > 200",
    "covers": lambda amount: amount is not None and amount > 200,
}
RULES: Dict[str, Rule] = {
    "five_small": Rule("5", lambda link: 5, **SMALL),
    "six_large": Rule("6", lambda link: 6, **LARGE),
    "reads_small": Rule("COALESCE(account.a_score, 9)", _score_or_nine, **SMALL),
    "reads_all": Rule("COALESCE(account.a_score, 9)", _score_or_nine),
    "seven": Rule("7", lambda link: 7),
    "copy": Rule("account.a_score", _score, copy=True),
    "copy_again": Rule("account.a_score", _score, copy=True),
}


def _orders() -> List[Tuple[str, ...]]:
    """Every order of up to three rules in which one is a copy, as a sentinel needs."""
    return [
        order
        for size in (1, 2, 3)
        for order in permutations(RULES, size)
        if any(RULES[name].copy for name in order)
    ]


def _owner(order: Tuple[str, ...], row: Tuple[Optional[str], Optional[int]]) -> Tuple[Any, Any]:
    """The line a row belongs to and the value it holds; no line, and NULL, for a row no rule covers."""
    link, amount = row
    for name in order:
        rule = RULES[name]
        if rule.covers(amount):
            if rule.copy and link is None:
                return SENTINEL_LINE, -1
            return name, rule.value(link)
    return None, None


def _counted(order: Tuple[str, ...], held: List[Any]) -> Dict[str, Tuple[int, int]]:
    contract = yaml.safe_load(_CONTRACT_TEXT)
    by_id = {entry["exposeId"]: entry for entry in contract["exposes"]}
    by_id["invoice"]["contract"]["invariants"] = [
        {
            "id": name,
            "derive": "a_score",
            "expr": RULES[name].text,
            **({} if RULES[name].when is None else {"when": RULES[name].when}),
        }
        for name in order
    ]
    model = model_from_contract(contract)
    tables = {
        "account": stored_rows(model, "account", ["a_id", "a_score"], [*map(list, SCORES.items())]),
        "invoice": stored_rows(
            model,
            "invoice",
            ["i_id", "i_account", "i_amount", "a_score"],
            [[str(at), *row, held[at]] for at, row in enumerate(ROWS)],
        ),
    }
    link = {"relationship": "account", "sentinels": {"a_score": "-1"}}
    source = RuleSource(extension={"links": [link]})
    shares = rule_shares(contract, "invoice", tables, source)
    return {share.rule_id: (share.holds.satisfied, share.holds.total) for share in shares}


@pytest.mark.parametrize("order", _orders(), ids="-".join)
def test_each_row_is_counted_in_its_owners_line_and_in_no_other(order: Tuple[str, ...]) -> None:
    owners, held = zip(*(_owner(order, row) for row in ROWS), strict=True)
    lines = [*order, SENTINEL_LINE]
    right = {line: (owners.count(line), owners.count(line)) for line in lines}
    assert _counted(order, list(held)) == right
    for at, owner in enumerate(owners):
        damaged = [*held]
        damaged[at] = WRONG
        expected = dict(right)
        if owner is not None:
            expected[owner] = (right[owner][0] - 1, right[owner][1])
        assert _counted(order, damaged) == expected, f"row {ROWS[at]} belongs to {owner}"
