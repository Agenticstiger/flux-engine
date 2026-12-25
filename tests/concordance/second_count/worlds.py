# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A small library, with random rows: right by construction, then broken one cell at a time.

The cells are written as a run writes them (a date as ``YYYY-MM-DD``, a decimal as text), so
both counts read the same values. Members without a loan, loans without a member and loans
whose two-column shelf key is half filled are all among the right rows.
"""

from __future__ import annotations

import copy
import random
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

CITY = {"north": "Aarau", "south": "Lugano", "west": "Nyon"}
BRANCHES = sorted(CITY)
#: Shelves in each room; a branch keeps its books in the room of its own number.
SHELVES = 3
#: No right member has more loans than this.
MOST_LOANS = 7

TYPES = {
    "member": {
        "id": "INTEGER",
        "joined": "DATE",
        "loans": "INTEGER",
        "fees": "DECIMAL(9,2)",
        "longest": "INTEGER",
        "north": "INTEGER",
        "grade": "VARCHAR",
        "shortest": "INTEGER",
    },
    "card": {"card_id": "INTEGER", "member_id": "INTEGER"},
    "shelf": {"shelf_id": "INTEGER", "room": "INTEGER", "number": "INTEGER", "wing": "VARCHAR"},
    "loan": {
        "loan_id": "INTEGER",
        "member_id": "INTEGER",
        "taken": "DATE",
        "due": "DATE",
        "days": "INTEGER",
        "fee": "DECIMAL(7,2)",
        "branch": "VARCHAR",
        "city": "VARCHAR",
        "room": "INTEGER",
        "number": "INTEGER",
        "late_fee": "DECIMAL(7,2)",
        "term": "VARCHAR",
        "joined": "DATE",
        "turn": "INTEGER",
        "half_fee": "DECIMAL(7,2)",
        "overdue": "BOOLEAN",
    },
}
_KEYS = {"member": "id", "card": "card_id", "shelf": "shelf_id", "loan": "loan_id"}

#: The contract's rules of ``loan``, several derives of one column among them.
RULES = [
    {"id": "due_after_taken", "check": "due >= taken"},
    {"id": "north_fee", "check": "fee <= 5.00", "when": "branch = 'north'"},
    {"id": "loan_days", "derive": "days", "expr": "DAYS_BETWEEN(taken, due)"},
    {"id": "late_fee_of_fee", "derive": "late_fee", "expr": "ROUND(fee * 1.5, 1)"},
    {"id": "term_in_the_north", "derive": "term", "expr": "'near'", "when": "branch = 'north'"},
    {
        "id": "term_of_loan",
        "derive": "term",
        "expr": "CASE WHEN days > 14 THEN 'long' ELSE 'short' END",
    },
    {"id": "known_branch", "check": "branch IN ('north', 'south', 'west')"},
    {
        "id": "within_limits",
        "check": "NOT (days > 29) AND COALESCE(fee, 0) BETWEEN 0 AND 5.00 OR days < 0 - 100",
    },
    {
        "id": "shelf_of_branch",
        "check": "shelf.wing = branch",
        "when": "room IS NOT NULL AND number IS NOT NULL",
    },
    {"id": "city_of_branch", "dependency": {"from": ["branch"], "to": ["city"]}},
    {"id": "city_of_shelf", "dependency": {"from": ["room", "number"], "to": ["city"]}},
    {
        "id": "taken_after_joining",
        "check": "taken >= member.joined",
        "when": "member_id IS NOT NULL",
    },
    {
        "id": "city_of_the_north",
        "check": "COALESCE(city, '') NOT IN ('Lugano', 'Nyon')",
        "when": "branch = 'north'",
    },
    {"id": "days_outside_the_long_ones", "check": "COALESCE(days, 0) NOT BETWEEN 30 AND 40"},
    {"id": "due_by_days", "check": "ADD_DAYS(taken, days) = due"},
    {"id": "due_within_two_months", "check": "due <= ADD_MONTHS(taken, 2)"},
    {"id": "due_a_year_on", "check": "YEARS_BETWEEN(ADD_YEARS(taken, -1), due) = 1"},
    {"id": "due_this_month_or_next", "check": "MONTHS_BETWEEN(taken, due) BETWEEN 0 AND 1"},
    {"id": "thirds_of_fee", "check": "fee / 3 * 3 <= 5.00"},
    {"id": "fee_per_day", "check": "COALESCE(fee / days, 0) <= 5.00"},
    {"id": "days_and_fee", "check": "days + fee <= 34.00"},
    {"id": "half_of_fee", "derive": "half_fee", "expr": "ROUND(fee * 0.5, 1, 'HALF_TO_EVEN')"},
    {
        "id": "overdue_after_two_weeks",
        "derive": "overdue",
        "expr": "CASE WHEN days > 14 THEN TRUE ELSE FALSE END",
    },
    {"id": "late_loans_are_long", "check": "days <= 29", "when": "taken >= DATE '2026-02-01'"},
    {
        "id": "north_is_in_aarau",
        "check": "city IS NOT DISTINCT FROM 'Aarau'",
        "when": "branch IS NOT DISTINCT FROM 'north'",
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
    {
        "id": "longest_of_member",
        "derive": "longest",
        "aggregate": {"function": "max", "column": "days", "from": "loan", "via": "member"},
    },
    {
        "id": "north_of_member",
        "derive": "north",
        "aggregate": {
            "function": "count",
            "from": "loan",
            "via": "member",
            "filter": "branch = 'north'",
        },
    },
    {
        "id": "shortest_of_member",
        "derive": "shortest",
        "aggregate": {"function": "min", "column": "days", "from": "loan", "via": "member"},
    },
]
#: The relationships a run lays out by a count of children, which is when an aggregate is counted.
COUNTED = frozenset({("loan", "member")})
#: The copy the shared column of the relationship makes, as a run records it.
COPIES = (
    ("member.joined", "joined", "member.joined", None),
    ("wing", "branch", "shelf.wing", None),
)

#: A count or a mean of a member's loans inside an expression is more than the contract language
#: writes.
BUNDLE_RULES = [
    {
        "id": "few_loans",
        "language": "flux-expr/2",
        "check": f"COUNT(CHILDREN.loan) <= {MOST_LOANS}",
    },
    {
        "id": "mean_within_longest",
        "language": "flux-expr/2",
        "check": "COALESCE(AVG(CHILDREN.loan, days), 0) <= COALESCE(longest, 0)",
    },
    {
        "id": "shortest_within_longest",
        "language": "flux-expr/2",
        "check": "COALESCE(MIN(CHILDREN.loan, days), 0) <= COALESCE(longest, 0)",
    },
]
#: The bundle's own derive: over a member's loans, with a condition.
MEMBER_BUNDLE_DERIVES = [
    {
        "id": "grade_of_member",
        "language": "flux-expr/2",
        "derive": "grade",
        "expr": "CASE WHEN COUNT(CHILDREN.loan) > 3 THEN 'high' ELSE 'low' END",
        "when": "id < 5",
    },
]


#: Each window over a member's loans: its call, what it sorts them by, and the value it gives
#: the loan at *place* among them, *held* being those loans in that order.
def _number(held, place):
    return place + 1


WINDOWS = {
    "row number": ("ROW_NUMBER()", "loan_id", _number),
    "row number, newest first": ("ROW_NUMBER()", "loan_id DESC", _number),
    "row number, several keys": ("ROW_NUMBER()", "branch DESC, days, loan_id", _number),
    "row number, unknown room first": ("ROW_NUMBER()", "room NULLS FIRST, loan_id", _number),
    "row number, unknown room last": ("ROW_NUMBER()", "room NULLS LAST, loan_id", _number),
    "row number, rooms downwards": ("ROW_NUMBER()", "room DESC, loan_id", _number),
    "row number, downwards, unknown first": (
        "ROW_NUMBER()",
        "room DESC NULLS FIRST, loan_id",
        _number,
    ),
    "rank": (
        "RANK()",
        "branch",
        lambda held, place: 1 + sum(row["branch"] < held[place]["branch"] for row in held),
    ),
    "rank downwards": (
        "RANK()",
        "branch DESC",
        lambda held, place: 1 + sum(row["branch"] > held[place]["branch"] for row in held),
    ),
    "dense rank": (
        "DENSE_RANK()",
        "branch",
        lambda held, place: 1
        + len({row["branch"] for row in held if row["branch"] < held[place]["branch"]}),
    ),
    "lag": (
        "LAG(loan_id, 1, 99)",
        "loan_id",
        lambda held, place: held[place - 1]["loan_id"] if place else 99,
    ),
    "lead": (
        "LEAD(loan_id, 2)",
        "loan_id",
        lambda held, place: held[place + 2]["loan_id"] if place + 2 < len(held) else None,
    ),
    "first value": ("FIRST_VALUE(days)", "loan_id", lambda held, place: held[0]["days"]),
    "last value": ("LAST_VALUE(days)", "loan_id", lambda held, place: held[-1]["days"]),
}


def window_rule(name):
    """The derive that fills ``turn`` with the window *name* over the loans of the row's member."""
    call, order_by, _ = WINDOWS[name]
    return {
        "id": "turn_of_member",
        "language": "flux-expr/2",
        "derive": "turn",
        "expr": f"{call} OVER (PARTITION BY member ORDER BY {order_by})",
        "when": "member_id IS NOT NULL",
    }


def _ordered(held, order_by):
    """*held* as *order_by* sorts it; a NULL comes last unless ``NULLS FIRST`` is written."""
    for key in reversed(order_by.split(", ")):
        column = key.split()[0]
        known = sorted(
            (row for row in held if row[column] is not None),
            key=lambda row: row[column],
            reverse=" DESC" in key,
        )
        unknown = [row for row in held if row[column] is None]
        held = unknown + known if "NULLS FIRST" in key else known + unknown
    return held


def fill_window(loans, name):
    """Write into ``turn`` of each loan with a member what the window *name* gives it."""
    columns = list(TYPES["loan"])
    _, order_by, value = WINDOWS[name]
    rows = [dict(zip(columns, row, strict=True)) for row in loans]
    for borrower in {row["member_id"] for row in rows} - {None}:
        held = _ordered([row for row in rows if row["member_id"] == borrower], order_by)
        for place, row in enumerate(held):
            loans[row["loan_id"]][columns.index("turn")] = value(held, place)


_SPELLED = {
    "INTEGER": "INT",
    "DATE": "DATE",
    "DECIMAL(7,2)": "DECIMAL(7,2)",
    "DECIMAL(9,2)": "DECIMAL(9,2)",
    "VARCHAR": "STRING",
    "BOOLEAN": "BOOLEAN",
}


def spelled(name):
    """The column types of one table as the contract writes them."""
    return {column: _SPELLED[kind] for column, kind in TYPES[name].items()}


#: The columns that hold one shared attribute: a loan's branch is the wing of its shelf.
_SHARED = {("shelf", "wing"), ("loan", "branch")}


def _expose(name, relationships=(), invariants=()):
    key = _KEYS[name]
    return {
        "exposeId": name,
        "contract": {
            "schema": [
                {
                    "name": column,
                    "type": kind,
                    **({"required": True} if column == key else {}),
                    **({"sharedAttribute": "wing"} if (name, column) in _SHARED else {}),
                }
                for column, kind in spelled(name).items()
            ],
            "invariants": list(invariants),
        },
        "semantics": {
            "entities": [{"name": name, "type": "primary", "expr": key}],
            "relationships": list(relationships),
        },
    }


def _link(to, cardinality, join, source, target, **extra):
    return {
        "name": to,
        "to": to,
        "fromColumns": source,
        "toColumns": target,
        "cardinality": cardinality,
        "joinType": join,
        **extra,
    }


CONTRACT = {
    "fluidVersion": "0.7.7",
    "kind": "DataProduct",
    "id": "library.loans",
    "exposes": [
        _expose("member", invariants=MEMBER_RULES),
        _expose("card", [_link("member", "one_to_one", "inner", ["member_id"], ["id"])]),
        _expose("shelf"),
        _expose(
            "loan",
            [
                _link(
                    "member",
                    "many_to_one",
                    "left",
                    ["member_id"],
                    ["id"],
                    sharedColumns=["joined"],
                ),
                _link("shelf", "many_to_one", "left", ["room", "number"], ["room", "number"]),
            ],
            RULES,
        ),
    ],
}

BUNDLE = {
    "kind": "Simulation",
    "spec": {
        "emits": [{"exposeId": name, "productRef": "library.loans"} for name in TYPES],
    },
    "extensions": {
        "com.agentics.flux/1": {
            "copies": True,
            "counts": [{"emit": "loan", "relationship": "member"}],
            "emits": {
                "loan": {"fidelity": {}},
                "member": {"rules": [*BUNDLE_RULES, *MEMBER_BUNDLE_DERIVES]},
            },
        }
    },
}


def _day(rng):
    return date(2026, 1, 1) + timedelta(days=rng.randrange(60))


def _maybe(rng, value):
    return None if rng.random() < 0.1 else value


def _money(value):
    return f"{value:.2f}"


def right_rows(seed, loans=40, members=8):
    """Rows of each table that hold every rule and every declared key."""
    rng = random.Random(seed)
    joined = [_day(rng) for _ in range(members)]
    shelf = [
        [room * SHELVES + number, room, number, branch]
        for room, branch in enumerate(BRANCHES)
        for number in range(SHELVES)
    ]
    loan = []
    for number in range(loans):
        # The last two members never borrow.
        borrower = _maybe(rng, number % (members - 2))
        since = joined[borrower or 0]
        taken = since + timedelta(days=rng.randrange(60))
        days = rng.randrange(30)
        room = rng.randrange(len(BRANCHES))
        branch = BRANCHES[room]
        fee = Decimal(rng.randrange(0, 501)) / 100
        late = (fee * Decimal("1.5")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        term = "near" if branch == "north" else "long" if days > 14 else "short"
        loan.append(
            [
                number,
                borrower,
                taken.isoformat(),
                (taken + timedelta(days=days)).isoformat(),
                days,
                _money(fee),
                branch,
                CITY[branch],
                _maybe(rng, room),
                _maybe(rng, rng.randrange(SHELVES)),
                _money(late),
                term,
                None if borrower is None else since.isoformat(),
                None if borrower is None else sum(1 for row in loan if row[1] == borrower) + 1,
                _money((fee * Decimal("0.5")).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)),
                days > 14,
            ]
        )
    member = []
    for number in range(members):
        held = [row for row in loan if row[1] == number]
        member.append(
            [
                number,
                joined[number].isoformat(),
                len(held),
                _money(sum((Decimal(row[5]) for row in held), Decimal(0))),
                max((row[4] for row in held), default=None),
                sum(1 for row in held if row[6] == "north"),
                ("high" if len(held) > 3 else "low") if number < 5 else None,
                min((row[4] for row in held), default=None),
            ]
        )
    card = [[number, number] for number in range(members // 2)]
    return {"member": member, "card": card, "shelf": shelf, "loan": loan}


def _another(rng, table, column):
    """A cell for *column*: often wrong for a rule or a key, sometimes NULL."""
    if rng.random() < 0.25:
        return None
    kind = TYPES[table][column]
    if column == "member_id":
        return rng.randrange(12)
    if column in ("room", "number"):
        return rng.randrange(SHELVES + 1)
    if kind == "INTEGER":
        return rng.randrange(40)
    if kind == "BOOLEAN":
        return rng.random() < 0.5
    if kind == "DATE":
        return _day(rng).isoformat()
    if column == "term":
        return rng.choice(["near", "long", "short"])
    if kind == "VARCHAR":
        return rng.choice(BRANCHES if column in ("branch", "wing") else sorted(CITY.values()))
    return _money(Decimal(rng.randrange(-200, 900)) / 100)


def broken(seed, tables, breaks):
    """*tables* with *breaks* cells changed.

    Every table's own key is left alone, and so is the shelves' two-column key: what a repeated
    parent key counts is not settled.
    """
    rng = random.Random(seed)
    out = copy.deepcopy(tables)
    cells = [
        (table, column)
        for table, columns in TYPES.items()
        for column in columns
        if column != _KEYS[table] and not (table == "shelf" and column in ("room", "number"))
    ]
    for _ in range(breaks):
        table, column = rng.choice(cells)
        row = rng.choice(out[table])
        row[list(TYPES[table]).index(column)] = _another(rng, table, column)
    return out
