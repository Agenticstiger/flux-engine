# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A small library, with random rows: right by construction, then broken one cell at a time.

The cells are written as a run writes them (a date as ``YYYY-MM-DD``, a decimal as text), so
both counts read the same values.
"""

from __future__ import annotations

import copy
import random
from datetime import date, timedelta
from decimal import Decimal

CITY = {"north": "Aarau", "south": "Lugano", "west": "Nyon"}

TYPES = {
    "member": {"id": "INTEGER", "joined": "DATE", "loans": "INTEGER", "fees": "DECIMAL(9,2)"},
    "card": {"card_id": "INTEGER", "member_id": "INTEGER"},
    "loan": {
        "loan_id": "INTEGER",
        "member_id": "INTEGER",
        "taken": "DATE",
        "due": "DATE",
        "days": "INTEGER",
        "fee": "DECIMAL(7,2)",
        "branch": "VARCHAR",
        "city": "VARCHAR",
    },
}

RULES = [
    {"id": "due_after_taken", "check": "due >= taken"},
    {"id": "north_fee", "check": "fee <= 5.00", "when": "branch = 'north'"},
    {"id": "loan_days", "derive": "days", "expr": "DAYS_BETWEEN(taken, due)"},
    {"id": "city_of_branch", "dependency": {"from": ["branch"], "to": ["city"]}},
    {
        "id": "taken_after_joining",
        "check": "taken >= member.joined",
        "when": "member_id IS NOT NULL",
    },
]
#: The member's own columns that are summed up from the loans pointing to it.
MEMBER_RULES = [
    {
        "id": "loans_of_member",
        "derive": "loans",
        "aggregate": {"function": "count", "from": "loan", "via": "member"},
    },
    {
        "id": "fees_of_member",
        "derive": "fees",
        "aggregate": {
            "function": "sum",
            "column": "fee",
            "from": "loan",
            "via": "member",
            "ifNone": 0,
        },
    },
]
#: The relationships a run lays out by a count of children, which is when an aggregate is counted.
COUNTED = frozenset({("loan", "member")})

#: A sum over a member's loans is more than the contract language writes, so the bundle holds it.
BUNDLE_RULES = [
    {"id": "few_loans", "language": "flux-expr/2", "check": "COUNT(CHILDREN.loan) <= 5"}
]

#: The rules whose lines count each row by itself, so that the rows they name can be handed back.
ROW_RULES = (
    "due_after_taken",
    "north_fee",
    "loan_days",
    "taken_after_joining",
    "few_loans",
    "loans_of_member",
    "fees_of_member",
)

_SPELLED = {
    "INTEGER": "INT",
    "DATE": "DATE",
    "DECIMAL(7,2)": "DECIMAL(7,2)",
    "DECIMAL(9,2)": "DECIMAL(9,2)",
    "VARCHAR": "STRING",
}


def _schema(name, required):
    return [
        {
            "name": column,
            "type": _SPELLED[kind],
            **({"required": True} if column == required else {}),
        }
        for column, kind in TYPES[name].items()
    ]


def _expose(name, key, relationships=(), invariants=()):
    return {
        "exposeId": name,
        "contract": {"schema": _schema(name, key), "invariants": list(invariants)},
        "semantics": {
            "entities": [{"name": name, "type": "primary", "expr": key}],
            "relationships": list(relationships),
        },
    }


def _to_member(cardinality, join):
    return {
        "name": "member",
        "to": "member",
        "fromColumns": ["member_id"],
        "toColumns": ["id"],
        "cardinality": cardinality,
        "joinType": join,
    }


CONTRACT = {
    "fluidVersion": "0.7.7",
    "kind": "DataProduct",
    "id": "library.loans",
    "exposes": [
        _expose("member", "id", invariants=MEMBER_RULES),
        _expose("card", "card_id", [_to_member("one_to_one", "inner")]),
        _expose("loan", "loan_id", [_to_member("many_to_one", "left")], RULES),
    ],
}

BUNDLE = {
    "kind": "Simulation",
    "spec": {
        "emits": [{"exposeId": name, "productRef": "library.loans"} for name in TYPES],
    },
    "extensions": {"com.agentics.flux/1": {"emits": {"member": {"rules": BUNDLE_RULES}}}},
}


def _day(rng):
    return date(2026, 1, 1) + timedelta(days=rng.randrange(60))


def _maybe(rng, value):
    return None if rng.random() < 0.1 else value


def right_rows(seed, loans=40, members=8):
    """Rows of each table that hold every rule and every declared key."""
    rng = random.Random(seed)
    member = [[number, _day(rng).isoformat(), 0, 0] for number in range(members)]
    card = [[number, number] for number in range(members // 2)]
    loan = []
    for number in range(loans):
        borrower = _maybe(rng, number % members)
        joined = date.fromisoformat(member[borrower or 0][1])
        taken = joined + timedelta(days=rng.randrange(60))
        days = rng.randrange(30)
        branch = rng.choice(sorted(CITY))
        loan.append(
            [
                number,
                borrower,
                taken.isoformat(),
                (taken + timedelta(days=days)).isoformat(),
                days,
                f"{rng.randrange(0, 501) / 100:.2f}",
                branch,
                CITY[branch],
            ]
        )
    for row in member:
        fees = [Decimal(loaned[5]) for loaned in loan if loaned[1] == row[0]]
        row[2], row[3] = len(fees), f"{sum(fees, Decimal(0)):.2f}"
    return {"member": member, "card": card, "loan": loan}


def _another(rng, table, column):
    """A cell for *column*: often wrong for a rule or a key, sometimes NULL."""
    if rng.random() < 0.25:
        return None
    kind = TYPES[table][column]
    if column in ("member_id", "id"):
        return rng.randrange(12)
    if kind == "INTEGER":
        return rng.randrange(40)
    if kind == "DATE":
        return _day(rng).isoformat()
    if kind == "VARCHAR":
        return rng.choice(sorted(CITY) if column == "branch" else sorted(CITY.values()))
    return f"{rng.randrange(-200, 900) / 100:.2f}"


def broken(seed, tables, breaks):
    """*tables* with *breaks* cells changed. The keys of ``loan`` and ``card`` are left alone."""
    rng = random.Random(seed)
    out = copy.deepcopy(tables)
    cells = [
        (table, column)
        for table, columns in TYPES.items()
        for column in columns
        if column not in ("loan_id", "card_id", "id")
    ]
    for _ in range(breaks):
        table, column = rng.choice(cells)
        row = rng.choice(out[table])
        row[list(TYPES[table]).index(column)] = _another(rng, table, column)
    return out
