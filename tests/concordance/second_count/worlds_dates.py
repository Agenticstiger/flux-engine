# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A small sports society: regions, clubs, memberships, and the visits and bookings of members.

A club's period lies within its region's, a membership's within its club's, a visit's day and a
booking's period within their membership's, so each chain has an outer level. Each membership is a
pair of a club and a member (a bridge), and so is each day pass (an association). The rows are
right by construction, then broken one cell at a time, and written as a run writes them.
"""

from __future__ import annotations

import copy
import random
from datetime import date, timedelta

TYPES = {
    "region": {"region_id": "INTEGER", "opened_on": "DATE", "closed_on": "DATE"},
    "club": {
        "club_id": "INTEGER",
        "region_id": "INTEGER",
        "opened_on": "DATE",
        "closed_on": "DATE",
    },
    "member": {"member_id": "INTEGER"},
    "membership": {
        "membership_id": "INTEGER",
        "club_id": "INTEGER",
        "member_id": "INTEGER",
        "began_on": "DATE",
        "ended_on": "DATE",
    },
    "day_pass": {"pass_id": "INTEGER", "club_id": "INTEGER", "member_id": "INTEGER"},
    "visit": {"visit_id": "INTEGER", "membership_id": "INTEGER", "visited_on": "DATE"},
    "booking": {
        "booking_id": "INTEGER",
        "membership_id": "INTEGER",
        "from_on": "DATE",
        "to_on": "DATE",
    },
}
_SPELLED = {"INTEGER": "INT", "DATE": "DATE", "TIMESTAMP": "TIMESTAMP"}
#: The dates alone, and the visits and bookings as instants under parents that hold days.
VARIANTS = {"dates": "DATE", "timestamps": "TIMESTAMP"}
_INSTANTS = {"visit": ("visited_on",), "booking": ("from_on", "to_on")}

UNTIL = date(2025, 12, 31)
#: The region that closes, and its last day.
CLOSING, LAST_DAY = 1, date(2025, 6, 30)


def types(variant):
    """The DuckDB column types of each table under *variant*."""
    held = {name: dict(columns) for name, columns in TYPES.items()}
    for name, columns in _INSTANTS.items():
        held[name].update(dict.fromkeys(columns, VARIANTS[variant]))
    return held


def _relationship(name, column):
    return {
        "name": name,
        "to": name,
        "fromColumns": [column],
        "toColumns": [column],
        "cardinality": "many_to_one",
        "joinType": "left",
    }


_LINKS = {
    "club": [_relationship("region", "region_id")],
    "membership": [_relationship("club", "club_id"), _relationship("member", "member_id")],
    "day_pass": [_relationship("club", "club_id"), _relationship("member", "member_id")],
    "visit": [_relationship("membership", "membership_id")],
    "booking": [_relationship("membership", "membership_id")],
}


def contract(variant):
    """The data product, its columns typed as *variant* has them."""
    exposes = []
    for name, columns in types(variant).items():
        key = next(iter(columns))
        exposes.append(
            {
                "exposeId": name,
                "contract": {
                    "schema": [
                        {
                            "name": column,
                            "type": _SPELLED[kind],
                            **({"required": True} if column == key else {}),
                        }
                        for column, kind in columns.items()
                    ],
                    "invariants": [],
                },
                "semantics": {
                    "entities": [{"name": name, "type": "primary", "expr": key}],
                    "relationships": _LINKS.get(name, []),
                },
            }
        )
    return {"fluidVersion": "0.7.7", "kind": "DataProduct", "id": "sports.society"} | {
        "exposes": exposes
    }


def _period(emit, relationship):
    return {"emit": emit, "relationship": relationship, "lifetime": True}


def bundle():
    """The Simulation that declares the lifetimes, the ties, the bridge and the association."""
    pair = ["club", "member"]
    return {
        "kind": "Simulation",
        "spec": {
            "emits": [{"exposeId": name, "productRef": "sports.society"} for name in TYPES],
            "timeBounds": {"start": "2023-01-01T00:00:00Z", "end": "2025-12-31T23:59:59Z"},
        },
        "extensions": {
            "com.agentics.flux/1": {
                "lifetimes": [
                    {"emit": "region", "start": "opened_on", "end": "closed_on"},
                    {"emit": "club", "start": "opened_on", "end": "closed_on"},
                    {"emit": "membership", "start": "began_on", "end": "ended_on"},
                    {"emit": "booking", "start": "from_on", "end": "to_on"},
                ],
                "within": [
                    _period("club", "region"),
                    _period("membership", "club"),
                    {"emit": "visit", "relationship": "membership", "date": "visited_on"},
                    _period("booking", "membership"),
                ],
                "bridges": [{"emit": "membership", "relationships": pair}],
                "associations": [{"emit": "day_pass", "relationships": pair}],
            }
        },
    }


def _within(rng, start, end):
    """A period inside the parent's (*start*, *end*); open only where the parent is."""
    begins = start + timedelta(days=rng.randrange(1, 40))
    stops = begins + timedelta(days=rng.randrange(60, 200))
    if end is None:
        return begins, None if rng.random() < 0.5 else stops
    return begins, min(stops, end)


def right_rows(seed):
    """Rows of each table, days as ``date`` or ``None``, that hold every line."""
    rng = random.Random(seed)
    regions = [(date(2023, 1, 1), LAST_DAY if n == CLOSING else None) for n in range(3)]
    clubs = [_within(rng, *regions[n % 3]) for n in range(5)]
    held = []
    for number in range(12):
        club, member = number % 5, number % 4
        held.append((club, member, *_within(rng, *clubs[club])))
    visits, bookings = [], []
    for membership, (_, _, start, end) in enumerate(held):
        # The first and the last day of a membership are inside it.
        last = end or min(start + timedelta(days=90), UNTIL)
        for day in (start, last, start + (last - start) // 2):
            visits.append([len(visits), membership, day])
        bookings.append([len(bookings), membership, start, end])
        bookings.append([len(bookings), membership, start, last])
        if end is not None:
            bookings[-2][3] = last
    passes = [[n, n % 5, n % 4] for n in range(10)]
    return {
        "region": [[n, *life] for n, life in enumerate(regions)],
        "club": [[n, n % 3, *life] for n, life in enumerate(clubs)],
        "member": [[n] for n in range(4)],
        "membership": [[n, *row] for n, row in enumerate(held)],
        "day_pass": passes,
        "visit": visits,
        "booking": bookings,
    }


def _instant(day, last):
    """A day as a run writes a TIMESTAMP (KERNEL-SPEC section 9): midnight, or its last instant."""
    return f"{day}T{'23:59:59.999' if last else '00:00:00.000'}Z"


def written(tables, variant):
    """*tables* as a run writes them under *variant*."""
    held = types(variant)
    out = {}
    for name, rows in tables.items():
        columns = list(held[name].items())
        out[name] = [
            [
                (
                    cell
                    if not isinstance(cell, date)
                    # An end holds its whole day, and so does a visit on a last day.
                    else (
                        _instant(cell, last=column in ("to_on", "visited_on"))
                        if kind == "TIMESTAMP"
                        else cell.isoformat()
                    )
                )
                for cell, (column, kind) in zip(row, columns, strict=True)
            ]
            for row in rows
        ]
    return out


#: Right rows hold NULL only as the end of an open period. A broken cell may be NULL anywhere,
#: a start and a visit's day too, and such a row is then not covered.


def _another(rng, column):
    if column.endswith("_id"):
        return rng.choice([None, 0, 1, 2, 3, 4, 77])
    days = date(2022, 12, 1) + timedelta(days=rng.randrange(1150))
    return rng.choice([days, days, None])


def broken(seed, tables, breaks):
    """*tables* with *breaks* cells changed; no table's own key is."""
    rng = random.Random(seed)
    out = copy.deepcopy(tables)
    cells = [(table, column) for table, columns in TYPES.items() for column in list(columns)[1:]]
    for _ in range(breaks):
        table, column = rng.choice(cells)
        row = rng.choice(out[table])
        row[list(TYPES[table]).index(column)] = _another(rng, column)
    return out
