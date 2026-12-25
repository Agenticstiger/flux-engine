# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A small fleet with histories: vehicles kept as versions, their depots, and the depots' bays.

The rows are right by construction, then broken one cell at a time. The cells are written as a
run writes them, so both counts read the same values.
"""

from __future__ import annotations

import copy
import random
from datetime import date, timedelta

TYPES = {
    "depot": {"depot_id": "INTEGER", "region": "VARCHAR", "opened_on": "DATE", "closed_on": "DATE"},
    "vehicle_version": {
        "version_id": "INTEGER",
        "vehicle_id": "INTEGER",
        "depot_id": "INTEGER",
        "valid_from": "DATE",
        "valid_to": "DATE",
        "status": "VARCHAR",
    },
    "bay": {"bay_id": "INTEGER", "depot_id": "INTEGER"},
}
_KEYS = {"depot": "depot_id", "vehicle_version": "version_id", "bay": "bay_id"}
_SPELLED = {"INTEGER": "INT", "DATE": "DATE", "TIMESTAMP": "TIMESTAMP", "VARCHAR": "STRING"}

OPEN = "9999-12-31"
UNTIL = date(2025, 12, 31)
#: The depot that closes, and its last day.
CLOSING, LAST_DAY = 1, date(2025, 6, 30)
#: Each way of writing a history: how versions meet, how an entity ends, and what an open end is.
VARIANTS = {
    "next start, last version closed": {"chain": "nextStart", "mode": "closeLast", "open": None},
    "day before, final version": {"chain": "dayBefore", "mode": "finalVersion", "open": None},
    "next start, open end written": {"chain": "nextStart", "mode": "finalVersion", "open": OPEN},
    #: No ``end``: a vehicle ends only because its depot closes (``parent.lifetime``).
    "closed only with the parent": {"chain": "nextStart", "mode": None, "open": None},
    #: The history's own columns are TIMESTAMP: its instants are the days above, at midnight.
    "timestamps": {"chain": "nextStart", "mode": "closeLast", "open": OPEN, "unit": "TIMESTAMP"},
}
_WINDOW = ("valid_from", "valid_to")


def types(variant):
    """The DuckDB column types of each table under *variant*."""
    unit = VARIANTS[variant].get("unit", "DATE")
    held = {name: dict(columns) for name, columns in TYPES.items()}
    held["vehicle_version"].update(dict.fromkeys(_WINDOW, unit))
    return held


def contract(variant):
    """``CONTRACT`` with the history's own columns typed as *variant* has them."""
    out = copy.deepcopy(CONTRACT)
    for expose in out["exposes"]:
        for column in expose["contract"]["schema"]:
            column["type"] = _SPELLED[types(variant)[expose["exposeId"]][column["name"]]]
    return out


def _instant(day, last=False):
    """A day as a run writes a TIMESTAMP (KERNEL-SPEC section 9): midnight, or its last instant."""
    return None if day is None else f"{day}T{'23:59:59.999' if last else '00:00:00.000'}Z"


def written(tables, variant):
    """*tables* as *variant* stores them: a day in the history's own columns becomes an instant."""
    if VARIANTS[variant].get("unit") != "TIMESTAMP":
        return tables
    out = copy.deepcopy(tables)
    start, end = (list(TYPES["vehicle_version"]).index(column) for column in _WINDOW)
    for row in out["vehicle_version"]:
        row[start] = _instant(row[start])
        # A closed end on the depot's last day is that day's last instant.
        row[end] = _instant(row[end], last=row[end] == LAST_DAY.isoformat())
    return out


def spelled(name):
    """The column types of one table as the contract writes them."""
    return {column: _SPELLED[kind] for column, kind in TYPES[name].items()}


def _expose(name, entities, relationships=(), dimensions=()):
    key = _KEYS[name]
    semantics = {"entities": entities, "relationships": list(relationships)}
    if dimensions:
        semantics["dimensions"] = list(dimensions)
    return {
        "exposeId": name,
        "contract": {
            "schema": [
                {"name": column, "type": kind, **({"required": True} if column == key else {})}
                for column, kind in spelled(name).items()
            ],
            "invariants": [],
        },
        "semantics": semantics,
    }


_TO_DEPOT = {
    "name": "depot",
    "to": "depot",
    "fromColumns": ["depot_id"],
    "toColumns": ["depot_id"],
    "cardinality": "many_to_one",
    "joinType": "left",
}


def _validity(column, end):
    key = "isEnd" if end else "isStart"
    return {"name": column, "type": "time", "typeParams": {"validityParams": {key: True}}}


CONTRACT = {
    "fluidVersion": "0.7.7",
    "kind": "DataProduct",
    "id": "fleet.depots",
    "exposes": [
        _expose("depot", [{"name": "depot", "type": "primary", "expr": "depot_id"}]),
        _expose(
            "vehicle_version",
            [
                {"name": "vehicle_version", "type": "primary", "expr": "version_id"},
                {"name": "vehicle", "type": "natural", "expr": "vehicle_id"},
            ],
            [_TO_DEPOT],
            [_validity("valid_from", False), _validity("valid_to", True)],
        ),
        _expose("bay", [{"name": "bay", "type": "primary", "expr": "bay_id"}], [_TO_DEPOT]),
    ],
}

COUNTS = [
    {
        "emit": "bay",
        "relationship": "depot",
        "minChildren": 2,
        "parentWhen": "region = 'eu'",
        "children": {"levels": ["2", "3"], "levelWeights": ["0.5", "0.5"]},
    }
]


def history(variant):
    """The history entry of ``vehicle_version`` written as *variant* says."""
    held = VARIANTS[variant]
    stamped = held.get("unit") == "TIMESTAMP"
    entry = {
        "emit": "vehicle_version",
        "entities": 8,
        "parent": {
            "relationship": "depot",
            "minChildren": 3,
            "parentWhen": "region = 'eu'",
            "lifetime": True,
        },
        "versions": {"levels": ["1", "2", "4"], "levelWeights": ["0.3", "0.4", "0.3"]},
        "start": {"bins": ["2023-02-01", "2024-01-01"], "binWeights": ["1"]},
        "length": {"bins": ["30", "200"], "binWeights": ["1"], "closed": "lower"},
        "until": _instant(UNTIL.isoformat(), last=True) if stamped else UNTIL.isoformat(),
        "chain": held["chain"],
        "tracked": [
            {
                "column": "status",
                "transitions": {"idle": {"active": "1"}, "active": {"idle": "1"}},
            }
        ],
    }
    if held["mode"] is not None:
        entry["end"] = {
            "mode": held["mode"],
            "share": "0.25",
            "column": "status",
            "value": "retired",
        }
    if held["open"] is not None:
        entry["openEnd"] = _instant(held["open"]) if stamped else held["open"]
    return entry


def bundle(variant):
    """The Simulation that declares the history, the counts and the depots' lifetimes."""
    return {
        "kind": "Simulation",
        "spec": {
            "emits": [{"exposeId": name, "productRef": "fleet.depots"} for name in TYPES],
            "timeBounds": {"start": "2023-01-01T00:00:00Z", "end": "2025-12-31T23:59:59Z"},
        },
        "extensions": {
            "com.agentics.flux/1": {
                "history": [history(variant)],
                "counts": copy.deepcopy(COUNTS),
                "lifetimes": [{"emit": "depot", "start": "opened_on", "end": "closed_on"}],
                "emits": {name: {"fidelity": {}} for name in TYPES},
            }
        },
    }


def right_rows(seed, variant):
    """Rows of each table that hold every line: two depots in the EU with vehicles, two without."""
    rng = random.Random(seed)
    held = VARIANTS[variant]
    open_end = held["open"]
    depot = [
        [number, "eu" if number < 2 else "us", "2023-01-01",
         LAST_DAY.isoformat() if number == CLOSING else None]
        for number in range(4)
    ]  # fmt: skip
    versions = []
    for vehicle in range(8):
        home = vehicle % 2
        last_day = LAST_DAY if home == CLOSING else UNTIL
        # Without an ``end``, only the depot's closing ends a vehicle.
        ends = home == CLOSING or (vehicle == 0 and held["mode"] is not None)
        start = date(2023, 2, 1) + timedelta(days=rng.randrange(60))
        starts = [start]
        for _ in range(rng.randrange(4)):
            starts.append(starts[-1] + timedelta(days=rng.randrange(30, 200)))
        for place, begins in enumerate(starts):
            last = place == len(starts) - 1
            status = "active" if place % 2 == 0 else "idle"
            stop = open_end
            if not last:
                meets = starts[place + 1]
                if held["chain"] == "dayBefore":
                    meets -= timedelta(days=1)
                stop = meets.isoformat()
            elif ends:
                if held["mode"] is not None:
                    status = "retired"
                if held["mode"] != "finalVersion":
                    # One vehicle of the closing depot stays to the depot's last day.
                    stays = vehicle == CLOSING
                    stop = last_day if stays else min(begins + timedelta(days=20), last_day)
                    stop = stop.isoformat()
            versions.append([len(versions), vehicle, home, begins.isoformat(), stop, status])
    bay = [[number, number % 2] for number in range(6)]
    return {"depot": depot, "vehicle_version": versions, "bay": bay}


def _day(rng):
    return (date(2022, 12, 1) + timedelta(days=rng.randrange(1150))).isoformat()


def _another(rng, table, column):
    """A cell for *column*: often wrong for a line, sometimes NULL.

    A version keeps its entity and its start: a history of rows without them is not defined.
    """
    if column == "depot_id":
        return rng.choice([None, 0, 1, 2, 3, 7])
    if column == "valid_from":
        return _day(rng)
    if column == "region":
        return rng.choice(["eu", "us", None])
    if column == "status":
        return rng.choice(["active", "idle", "retired"])
    return rng.choice([_day(rng), _day(rng), None, OPEN])


def broken(seed, tables, breaks):
    """*tables* with *breaks* cells changed; no table's own key is.

    The versions of an entity name one depot, as a history gives them: a depot changes on all of
    them, and a version moved to another entity takes that entity's depot.
    """
    rng = random.Random(seed)
    out = copy.deepcopy(tables)
    cells = [
        (table, column)
        for table, columns in TYPES.items()
        for column in columns
        if column != _KEYS[table]
    ]
    for _ in range(breaks):
        table, column = rng.choice(cells)
        columns = list(TYPES[table])
        row = rng.choice(out[table])
        if column == "vehicle_id":
            other = rng.choice(out[table])
            row[columns.index("vehicle_id")] = other[columns.index("vehicle_id")]
            row[columns.index("depot_id")] = other[columns.index("depot_id")]
            continue
        value = _another(rng, table, column)
        if table == "vehicle_version" and column == "depot_id":
            vehicle = columns.index("vehicle_id")
            for each in out[table]:
                if each[vehicle] == row[vehicle]:
                    each[columns.index(column)] = value
        else:
            row[columns.index(column)] = value
    return out
