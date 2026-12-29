# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Purchases that read a plan and a tariff as of their day, and what a venue holds.

A plan's versions are DATE and meet ``dayBefore``. A tariff's are TIMESTAMP, start at noon and
write their open end as the year 9999. A venue's lifetime is TIMESTAMP, and the events and rentals
inside it are DATE. The rows are fixed, each for one boundary. ``dayBefore`` on TIMESTAMP columns
cannot be declared (``history`` entries refuse it), so no row holds it.
"""

from __future__ import annotations

import copy

TYPES = {
    "plan_version": {
        "plan_version_id": "INTEGER",
        "plan_id": "INTEGER",
        "valid_from": "DATE",
        "valid_to": "DATE",
        "sold_from": "DATE",
        "sold_to": "DATE",
        "level": "VARCHAR",
    },
    "tariff_version": {
        "tariff_version_id": "INTEGER",
        "tariff_id": "INTEGER",
        "valid_from": "TIMESTAMP",
        "valid_to": "TIMESTAMP",
    },
    "venue": {"venue_id": "INTEGER", "opened_at": "TIMESTAMP", "closed_at": "TIMESTAMP"},
    "purchase": {
        "purchase_id": "INTEGER",
        "plan_id": "INTEGER",
        "tariff_id": "INTEGER",
        "ordered_on": "DATE",
        "plan_level": "VARCHAR",
    },
    "event": {"event_id": "INTEGER", "venue_id": "INTEGER", "held_on": "DATE"},
    "rental": {"rental_id": "INTEGER", "venue_id": "INTEGER", "from_on": "DATE", "to_on": "DATE"},
}
_SPELLED = {"INTEGER": "INT", "VARCHAR": "STRING", "DATE": "DATE", "TIMESTAMP": "TIMESTAMP"}
_OPEN = "9999-12-31T00:00:00.000Z"


def _at(day, hour="00"):
    return f"{day}T{hour}:00:00.000Z"


ROWS = {
    "plan_version": [
        # The first version of plan 1 stops being sold a day before it stops being valid.
        [1, 1, "2024-01-01", "2024-01-31", "2024-01-01", "2024-01-30", "basic"],
        [2, 1, "2024-02-01", "2024-03-31", "2024-02-01", "2024-03-31", "pro"],
        [3, 2, "2024-01-01", None, "2024-01-01", None, "team"],
    ],
    "tariff_version": [
        [1, 1, _at("2024-01-01", "12"), _at("2024-03-01", "12")],
        [2, 1, _at("2024-03-01", "12"), _OPEN],
    ],
    "venue": [
        [1, _at("2023-03-01", "12"), _at("2023-09-30", "12")],
        [2, _at("2023-01-01"), None],
    ],
    "purchase": [
        # The first day of a version; the tariff starts only at noon.
        [1, 1, 1, "2024-01-01", "basic"],
        # The last day of a version, on which it is no longer sold.
        [2, 1, 1, "2024-01-31", "basic"],
        [3, 1, 1, "2024-02-01", "pro"],
        # The last day of the last version.
        [4, 1, 1, "2024-03-31", "pro"],
        # After it and before the first: no version, so the sentinel's rows. The second is wrong.
        [5, 1, 1, "2024-04-01", "none"],
        [6, 1, 1, "2023-12-31", "basic"],
        # The day the tariff changes at noon.
        [7, 2, 1, "2024-03-01", "team"],
        # The day the open end is written as.
        [8, 2, 1, "9999-12-31", "team"],
    ],
    "event": [
        [1, 1, "2023-03-01"],
        [2, 1, "2023-09-30"],
        [3, 1, "2023-02-28"],
        [4, 1, "2023-10-01"],
        [5, 2, "2030-01-01"],
    ],
    "rental": [
        [1, 1, "2023-03-01", "2023-09-30"],
        [2, 1, "2023-02-28", "2023-03-05"],
        [3, 1, "2023-04-01", "2023-10-01"],
        [4, 2, "2023-01-01", "2023-01-02"],
        # Starts after the venue closed and ends before it starts.
        [5, 1, "2024-01-01", "2023-03-01"],
    ],
}


def rows(purchases=None):
    """A copy of the rows, with only the purchases of the given ids when some are given."""
    out = copy.deepcopy(ROWS)
    if purchases is not None:
        out["purchase"] = [row for row in out["purchase"] if row[0] in purchases]
    return out


def _relationship(name, to, column):
    return {
        "name": name,
        "to": to,
        "fromColumns": [column],
        "toColumns": [column],
        "cardinality": "many_to_one",
        "joinType": "left",
    }


_LINKS = {
    "purchase": [
        _relationship("plan", "plan_version", "plan_id"),
        _relationship("tariff", "tariff_version", "tariff_id"),
    ],
    "event": [_relationship("venue", "venue", "venue_id")],
    "rental": [_relationship("venue", "venue", "venue_id")],
}
#: The natural key of each versioned table.
_VERSIONED = {"plan_version": "plan_id", "tariff_version": "tariff_id"}


def contract():
    exposes = []
    for name, columns in TYPES.items():
        key = next(iter(columns))
        semantics = {
            "entities": [{"name": name, "type": "primary", "expr": key}],
            "relationships": _LINKS.get(name, []),
        }
        if name in _VERSIONED:
            semantics["entities"].append(
                {"name": f"{name}_of", "type": "natural", "expr": _VERSIONED[name]}
            )
            semantics["dimensions"] = [
                {"name": column, "type": "time", "typeParams": {"validityParams": {flag: True}}}
                for column, flag in (("valid_from", "isStart"), ("valid_to", "isEnd"))
            ]
        invariants = []
        if name == "purchase":
            invariants = [{"id": "level_of_plan", "derive": "plan_level", "expr": "plan.level"}]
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
                    "invariants": invariants,
                },
                "semantics": semantics,
            }
        )
    return {"fluidVersion": "0.7.7", "kind": "DataProduct", "id": "town.hall", "exposes": exposes}


def _history(emit, chain, **more):
    return {
        "emit": emit,
        "entities": 2,
        "versions": {"levels": ["1", "2", "3"], "levelWeights": ["0.4", "0.3", "0.3"]},
        "start": {"bins": ["2024-01-01", "2024-02-01"], "binWeights": ["1"]},
        "length": {"bins": ["30", "200"], "binWeights": ["1"], "closed": "lower"},
        "until": "2025-12-31",
        "chain": chain,
        **more,
    }


def _lifetime(emit, start, end):
    return {"emit": emit, "start": start, "end": end}


def bundle():
    """The Simulation that declares the histories, the as-of links and what hangs on them."""
    tariff = _history("tariff_version", "nextStart", openEnd=_OPEN)
    tariff["until"] = _at("2025-12-31")
    return {
        "kind": "Simulation",
        "spec": {"emits": [{"exposeId": name, "productRef": "town.hall"} for name in TYPES]},
        "extensions": {
            "com.agentics.flux/1": {
                "history": [_history("plan_version", "dayBefore"), tariff],
                "asOf": [
                    {"emit": "purchase", "relationship": name, "date": "ordered_on"}
                    for name in ("plan", "tariff")
                ],
                "links": [
                    {
                        "emit": "purchase",
                        "relationship": "plan",
                        "sentinels": {"plan_level": "none"},
                    }
                ],
                "lifetimes": [
                    _lifetime("plan_version", "sold_from", "sold_to"),
                    _lifetime("venue", "opened_at", "closed_at"),
                    _lifetime("rental", "from_on", "to_on"),
                ],
                "within": [
                    {"emit": "purchase", "relationship": "plan", "date": "ordered_on"},
                    {"emit": "event", "relationship": "venue", "date": "held_on"},
                    {"emit": "rental", "relationship": "venue", "lifetime": True},
                ],
            }
        },
    }
