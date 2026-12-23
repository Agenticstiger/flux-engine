# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Visits to garden plots: two small tables, and their joined rows counted by DuckDB.

The child is ``visit`` and the parent ``plot``, joined on two columns. :func:`oracle` counts every
statistic the block declares in SQL written from the specification, over the same rows the engine
reads, and shares no code with it.
"""

from __future__ import annotations

import copy
import random
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine.concordance.compiler import CompiledFidelity, compile_fidelity
from flux_engine.concordance.joined import JoinedRelationship, count_joined_rows
from flux_engine.concordance.predicate import expose_from_contract
from flux_stats.profile import SCHEMA_URL_1_8_0

Rows = List[Dict[str, Any]]

BITS = 16
RATIO_BINS = ["-1", "0", "0.5", "1", "1.5"]
DAY_MS = 86_400_000
DAYS_BINS = [str(-5 * DAY_MS), "0", str(5 * DAY_MS), str(20 * DAY_MS)]
MONEY_BINS = ["-40", "-10", "0", "10.5"]

INVARIANTS: List[Dict[str, Any]] = [
    {"id": "within_price", "check": "paid <= plot.price"},
    {"id": "guided_within_price", "check": "paid <= plot.price", "when": "kind = 'guided'"},
    {"id": "soil_follows_plot", "derive": "soil", "expr": "plot.soil"},
    {"id": "paid_by_kind", "dependency": {"from": ["kind"], "to": ["paid"]}},
]


def _column(name: str, declared: str) -> Dict[str, Any]:
    return {"name": name, "type": declared, "required": False}


def contract() -> Dict[str, Any]:
    return {
        "fluidVersion": "0.7.7",
        "kind": "DataProduct",
        "id": "gardens.visits",
        "name": "Garden Visits",
        "exposes": [
            {
                "exposeId": "visit",
                "kind": "table",
                "contract": {
                    "schema": [
                        _column("garden", "STRING"),
                        _column("plot_no", "INT"),
                        _column("kind", "STRING"),
                        _column("soil", "STRING"),
                        _column("paid", "DECIMAL(9,2)"),
                        _column("visited_at", "TIMESTAMP"),
                    ],
                    "invariants": copy.deepcopy(INVARIANTS),
                },
                "semantics": {
                    "relationships": [
                        {
                            "name": "plot",
                            "to": "plot",
                            "fromColumns": ["garden", "plot_no"],
                            "toColumns": ["garden", "plot_no"],
                            "cardinality": "many_to_one",
                        }
                    ]
                },
            },
            {
                "exposeId": "plot",
                "kind": "table",
                "contract": {
                    "schema": [
                        _column("garden", "STRING"),
                        _column("plot_no", "INT"),
                        _column("soil", "STRING"),
                        _column("price", "DECIMAL(9,2)"),
                        _column("opened_at", "TIMESTAMP"),
                    ]
                },
            },
        ],
    }


def tolerance(maximum: str = "0.05", **extra: Any) -> Dict[str, Any]:
    return {"type": "distance", "measure": "totalVariation", "max": maximum, **extra}


def declared(maximum: str = "0.05", **extra: Any) -> List[Dict[str, Any]]:
    held = tolerance(maximum, **extra)
    return [
        {
            "relationship": "plot",
            "rules": [
                {"rule": rule, "tolerance": held}
                for rule in ("within_price", "guided_within_price", "soil_follows_plot")
            ],
            "expressions": [
                {
                    "expression": {"ratio": {"column": "paid", "parent": "price"}},
                    "bins": RATIO_BINS,
                    "tolerance": held,
                },
                {
                    "expression": {"difference": {"column": "visited_at", "parent": "opened_at"}},
                    "bins": DAYS_BINS,
                    "tolerance": held,
                },
                {
                    "expression": {"difference": {"column": "paid", "parent": "price"}},
                    "bins": MONEY_BINS,
                    "tolerance": held,
                },
            ],
        }
    ]


def compiled(
    relationships: Optional[Sequence[Mapping[str, Any]]] = None,
    document: Optional[Mapping[str, Any]] = None,
) -> CompiledFidelity:
    document = contract() if document is None else dict(document)
    fidelity = {
        "encoding": {"fractionalBits": BITS, "rounding": "floor"},
        "records": {"min": 1, "max": 1_000_000},
        "columns": {"paid": {"range": {"min": "-1000", "max": "1000"}}},
        "properties": [],
        "relationships": list(declared() if relationships is None else relationships),
        "budget": {"maxChecksPerState": 20},
        "failureAction": "withholdBundle",
    }
    return compile_fidelity(
        contract=document,
        emit={"exposeId": "visit"},
        extension={"fidelity": fidelity},
        expose=expose_from_contract(document, "visit"),
    )


def _money(rng: random.Random, low: int, high: int) -> str:
    cents = rng.randint(low, high)
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02d}"


def _instant(rng: random.Random, first: int, last: int) -> str:
    return (
        f"2026-05-{rng.randint(first, last):02d}T{rng.randint(0, 23):02d}:00:"
        f"{rng.randint(0, 59):02d}.{rng.randint(0, 999):03d}Z"
    )


def world(seed: int, visits: int = 400) -> Tuple[Rows, Rows]:
    """Visits and plots with every case a joined row can be: orphan, NULL key, NULL and zero operands."""
    rng = random.Random(seed)

    def maybe(value: Any, share: float) -> Any:
        return None if rng.random() < share else value

    plots = [
        {
            "garden": garden,
            "plot_no": number,
            "soil": maybe(rng.choice(["clay", "loam", "sand"]), 0.1),
            "price": maybe(rng.choice(["0.00", _money(rng, -500, 4000), "20.00"]), 0.1),
            "opened_at": maybe(_instant(rng, 1, 12), 0.1),
        }
        for garden in ("north", "south")
        for number in range(1, 13)
    ]
    found = []
    for _ in range(visits):
        plot = rng.choice(plots)
        price = plot["price"]
        found.append(
            {
                "garden": maybe(plot["garden"], 0.05),
                # Numbers 13 and 14 name no plot.
                "plot_no": maybe(rng.choice([plot["plot_no"]] * 9 + [13, 14]), 0.05),
                "kind": maybe(rng.choice(["guided", "free"]), 0.1),
                "soil": maybe(rng.choice([plot["soil"], plot["soil"], "clay"]), 0.1),
                # The parent's own price puts a ratio of exactly one on a bin's edge.
                "paid": maybe(rng.choice([_money(rng, -800, 6000), price]), 0.1),
                "visited_at": maybe(_instant(rng, 1, 31), 0.1),
            }
        )
    return found, plots


def counted_all(
    held: CompiledFidelity, document: Mapping[str, Any], visits: Any, **parents: Any
) -> Dict[str, JoinedRelationship]:
    """The engine's counts over *visits* and the other tables, by relationship."""
    return count_joined_rows(
        document,
        held.block,
        visits,
        lambda name: (
            (parents[name], None) if name in parents else ([], ("FLX-8001", "no such emit"))
        ),
    )


def counted(
    held: CompiledFidelity, visits: Any, plots: Any, document: Optional[Mapping[str, Any]] = None
) -> JoinedRelationship:
    """The engine's counts over the two tables."""
    return counted_all(held, contract() if document is None else document, visits, plot=plots)[
        "plot"
    ]


# ---------------------------------------------------------------------------
# The count in SQL
# ---------------------------------------------------------------------------

#: A joined row's value is at least an edge, written without a division for a ratio.
_AtLeast = Callable[[str], str]


def _ratio_at_least(edge: str) -> str:
    return f"(CASE WHEN price > 0 THEN paid >= {edge} * price ELSE paid <= {edge} * price END)"


def _money_at_least(edge: str) -> str:
    return f"(paid - price >= {edge})"


def _days_at_least(edge: str) -> str:
    return f"(epoch_ms(visited_at) - epoch_ms(opened_at) >= {edge})"


def _histogram(at_least: _AtLeast, bins: Sequence[str], known: str) -> str:
    """One count per bin: closed below, open above, and the last closed on the grid's own step above."""
    edges = [f"{edge}::DECIMAL(30,8)" for edge in bins]
    top = f"({edges[-1]} + {1 / (1 << BITS):.16f}::DECIMAL(20,16))"
    highs = [*edges[1:-1], top]
    return ", ".join(
        f"count(*) FILTER (WHERE {known} AND {at_least(low)} AND NOT {at_least(high)})"
        for low, high in zip(edges[:-1], highs, strict=True)
    )


def oracle(visits: Rows, plots: Rows) -> Dict[str, Tuple[int, ...]]:
    """Every declared statistic's cells, by its id, counted by DuckDB."""
    import duckdb

    connection = duckdb.connect()
    connection.execute("SET TimeZone = 'UTC'")
    connection.execute(
        "CREATE TABLE visit (garden VARCHAR, plot_no INTEGER, kind VARCHAR, soil VARCHAR, "
        "paid DECIMAL(9,2), visited_at TIMESTAMPTZ)"
    )
    connection.execute(
        "CREATE TABLE plot (garden VARCHAR, plot_no INTEGER, soil VARCHAR, price DECIMAL(9,2), "
        "opened_at TIMESTAMPTZ)"
    )
    connection.executemany(
        "INSERT INTO visit VALUES (?, ?, ?, ?, ?, ?)", [list(row.values()) for row in visits]
    )
    connection.executemany(
        "INSERT INTO plot VALUES (?, ?, ?, ?, ?)", [list(row.values()) for row in plots]
    )
    joined = (
        "(SELECT v.kind, v.soil, v.paid, v.visited_at, p.soil AS plot_soil, p.price, p.opened_at "
        "FROM visit v JOIN plot p ON v.garden = p.garden AND v.plot_no = p.plot_no)"
    )

    def cells(columns: str) -> Tuple[int, ...]:
        found = connection.execute(f"SELECT {columns} FROM {joined}").fetchone()
        assert found is not None
        return tuple(int(count) for count in found)

    def share(holds: str, covered: str = "TRUE") -> Tuple[int, ...]:
        return cells(
            f"count(*) FILTER (WHERE {covered} AND ({holds}) IS NOT TRUE), "
            f"count(*) FILTER (WHERE {covered} AND ({holds}) IS TRUE)"
        )

    money = "paid IS NOT NULL AND price IS NOT NULL"
    days = "visited_at IS NOT NULL AND opened_at IS NOT NULL"
    try:
        return {
            "relationship:plot:rule:within_price": share("paid <= price"),
            "relationship:plot:rule:guided_within_price": share("paid <= price", "kind = 'guided'"),
            "relationship:plot:rule:soil_follows_plot": share(
                "soil IS NOT DISTINCT FROM plot_soil"
            ),
            "relationship:plot:expression:0": cells(
                _histogram(_ratio_at_least, RATIO_BINS, f"{money} AND price <> 0")
            ),
            "relationship:plot:expression:1": cells(_histogram(_days_at_least, DAYS_BINS, days)),
            "relationship:plot:expression:2": cells(_histogram(_money_at_least, MONEY_BINS, money)),
        }
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# A profile of the counts
# ---------------------------------------------------------------------------


def _statistic(cells: Sequence[int], bins: Sequence[str] = ()) -> Dict[str, Any]:
    group: Dict[str, Any] = {"group": "", "k": sum(cells), "status": "F"}
    group["binCounts" if bins else "levelCounts"] = list(cells)
    return {
        "definition": "marginalHistogram/1" if bins else "levelHistogram/1",
        "sampleSize": {"min": 1, "max": 1_000_000},
        "disclosure": "none",
        "groups": [group],
        **({"bins": list(bins)} if bins else {"levels": ["false", "true"]}),
    }


def profile(cells: Mapping[str, Sequence[int]], rows: int) -> Dict[str, Any]:
    """A profile that publishes *cells* as the joined-row tables of the relationship."""
    entries = declared()[0]
    prefix = "relationship:plot"
    ordered = {"domain": "number", "statistics": []}
    category = {"domain": "category", "statistics": []}
    instant = {"domain": "timestamp", "statistics": []}
    return {
        "_producer": "urn:example:flux-test-profiler",
        "_schemaURL": SCHEMA_URL_1_8_0,
        "encoding": {"fractionalBits": BITS, "rounding": "floor"},
        "disclosureRules": {"none": {}},
        "withoutNoise": ["joinedRows"],
        "tables": {
            "visit": {
                "rowCount": rows,
                "columns": {
                    "garden": category,
                    "plot_no": ordered,
                    "kind": category,
                    "soil": category,
                    "paid": ordered,
                    "visited_at": instant,
                },
            },
            "plot": {
                "columns": {
                    "garden": category,
                    "plot_no": ordered,
                    "soil": category,
                    "price": ordered,
                    "opened_at": instant,
                },
            },
        },
        "relationships": [
            {
                "name": "plot",
                "parent": {"table": "plot", "columns": ["garden", "plot_no"]},
                "child": {"table": "visit", "columns": ["garden", "plot_no"]},
                "statistics": [],
                "rules": [
                    {
                        "rule": entry["rule"],
                        "statistics": [_statistic(cells[f"{prefix}:rule:{entry['rule']}"])],
                    }
                    for entry in entries["rules"]
                ],
                "expressions": [
                    {
                        "expression": entry["expression"],
                        "statistics": [
                            _statistic(cells[f"{prefix}:expression:{index}"], entry["bins"])
                        ],
                    }
                    for index, entry in enumerate(entries["expressions"])
                ],
            }
        ],
    }
