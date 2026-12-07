# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Three small neutral worlds for the quality bench: a gym, a library and a garden.

Each world is a handful of related tables whose rows NumPy draws from stated
parameters (ADR 0003: nothing here is real data). A world holds

* a declaration of its tables and columns (:class:`WorldDecl`), from which the
  FLUID contract and the scoring metadata (:class:`WorldMeta`) are written;
* ``real(seed)``, the rows of the world that stands in for an owner's data;
* a profile of those rows (:func:`build_profile`), formed the way a profiler
  forms one: published counts of every column, of a column given another,
  and of the children per parent.

The bench writes the contract and the profile, lets ``fluxsim init`` declare a
bundle from them, runs it, and scores the generated rows against ``real(seed)``
with the report properties in :mod:`tests.accuracy.fidelity.s_metrics`.

The dependencies the worlds draw are the ones the engine reads from a profile:
a category given a column of the parent row, a number given a category of its
own row, and a number of children per parent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from tests.accuracy.fidelity.s_metrics import (
    CATEGORICAL,
    ID,
    NUMERICAL,
    Relationship,
    TableMeta,
    World,
    WorldMeta,
)

__all__ = [
    "ColumnDecl",
    "TableDecl",
    "WORLDS",
    "WorldDecl",
    "build_profile",
    "contract_text",
    "meta_of",
    "world_named",
]

KEY, FOREIGN_KEY, CATEGORY, NUMBER = "key", "fk", "category", "number"

SCHEMA_URL = "https://agenticstiger.github.io/flux/engine/spec/profile/1-4-0/FluxProfile.json"
SAMPLE = {"min": 1000, "max": 9999}
HISTOGRAM_BINS = 16


@dataclass(frozen=True)
class ColumnDecl:
    """One column: its kind, the levels of a category, and what it is drawn given.

    ``given`` names a category column of the same table; ``given_link`` is
    ``"<foreign key>.<parent column>"``, a category column of the row the key reaches.
    """

    name: str
    kind: str
    levels: Tuple[str, ...] = ()
    given: Optional[str] = None
    given_link: Optional[str] = None


@dataclass(frozen=True)
class TableDecl:
    name: str
    columns: Tuple[ColumnDecl, ...]

    def column(self, name: str) -> ColumnDecl:
        for column in self.columns:
            if column.name == name:
                return column
        raise KeyError(name)

    @property
    def key(self) -> str:
        return next(column.name for column in self.columns if column.kind == KEY)


@dataclass(frozen=True)
class WorldDecl:
    """A world: its tables, parent to child relationships and its real rows."""

    name: str
    domain: str
    tables: Tuple[TableDecl, ...]
    relationships: Tuple[Tuple[str, str, str], ...]  # (parent table, child table, child key column)
    real: Callable[[int], World] = field(compare=False)

    def table(self, name: str) -> TableDecl:
        for table in self.tables:
            if table.name == name:
                return table
        raise KeyError(name)


def meta_of(world: WorldDecl) -> WorldMeta:
    """The scoring metadata of *world*: keys are ids, categories and numbers keep their type."""
    kinds = {KEY: ID, FOREIGN_KEY: ID, CATEGORY: CATEGORICAL, NUMBER: NUMERICAL}
    tables = tuple(
        TableMeta(
            table.name, table.key, {column.name: kinds[column.kind] for column in table.columns}
        )
        for table in world.tables
    )
    relationships = tuple(
        Relationship(parent, world.table(parent).key, child, key)
        for parent, child, key in world.relationships
    )
    return WorldMeta(tables, relationships)


def contract_text(world: WorldDecl) -> str:
    """The FLUID contract of *world*: one table expose per table, keys and relationships declared."""
    out = [
        'fluidVersion: "0.7.7"',
        "kind: DataProduct",
        f"id: bench.{world.name}",
        f"name: {world.name}",
        "metadata:",
        "  owner:",
        "    team: bench-team",
        "exposes:",
    ]
    for table in world.tables:
        out += [
            f"  - exposeId: {table.name}",
            "    kind: table",
            "    binding:",
            "      platform: local",
            "      format: parquet",
            f"      location: {{ path: ./out/{table.name}.parquet }}",
            "    contract:",
            "      schema:",
        ]
        for column in table.columns:
            kind = "STRING" if column.kind == CATEGORY else "INT"
            out.append(f"        - {{ name: {column.name}, type: {kind}, required: true }}")
        out += ["    semantics:", "      entities:"]
        out.append(f"        - {{ name: {table.name}, type: primary, expr: {table.key} }}")
        links = [r for r in world.relationships if r[1] == table.name]
        if links:
            out.append("      relationships:")
            for parent, _, key in links:
                out += [
                    f"        - name: {parent}",
                    f"          to: {parent}",
                    f"          fromColumns: [{key}]",
                    f"          toColumns: [{world.table(parent).key}]",
                    "          cardinality: many_to_one",
                ]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# The profile
# ---------------------------------------------------------------------------


def _metric(definition: str, value: Any, rows: int) -> Dict[str, Any]:
    return {
        "definition": definition,
        "disclosure": "none",
        "sampleSize": {"min": rows, "max": rows},
        "status": "F",
        "value": value,
    }


def _edges(low: int, high: int, wanted: int) -> List[int]:
    """Whole-number bin edges over ``[low, high]``, the last bin closed above at the largest value.

    The last edge is the published maximum, never past it, so a generated value cannot leave
    the real range. A column that holds one value gets one bin one wide.
    """
    top = max(high, low + 1)
    raw = np.linspace(low, top, wanted + 1)
    edges = sorted({int(round(float(edge))) for edge in raw})
    edges[-1] = top
    return edges


def _histogram(
    values: Sequence[int], edges: List[int], group: str = ""
) -> Tuple[List[int], Dict[str, Any]]:
    counts, _ = np.histogram(np.asarray(values, dtype=np.int64), bins=np.asarray(edges))
    return [int(c) for c in counts], {
        "group": group,
        "k": int(len(values)),
        "binCounts": [int(c) for c in counts],
        "status": "F",
    }


def _levels(values: Sequence[str], levels: Tuple[str, ...], group: str = "") -> Dict[str, Any]:
    counts = [sum(1 for value in values if value == level) for level in levels]
    return {"group": group, "k": int(len(values)), "levelCounts": counts, "status": "F"}


def _parent_values(world: World, decl: WorldDecl, table: TableDecl, link: str) -> List[str]:
    """For each row of *table*, the value of the parent column ``link`` names (``fk.column``)."""
    key, column = link.split(".", 1)
    parent = next(p for p, c, k in decl.relationships if c == table.name and k == key)
    position = {value: i for i, value in enumerate(world[parent][decl.table(parent).key])}
    parent_column = world[parent][column]
    return [str(parent_column[position[value]]) for value in world[table.name][key]]


def _groups(keys: Sequence[str]) -> List[str]:
    return sorted(set(keys))


def build_profile(
    decl: WorldDecl, real: World, *, drop_dependencies: bool = False
) -> Dict[str, Any]:
    """A profile of *real* under *decl*, every cell published.

    *drop_dependencies* publishes every column on its own and leaves out the children
    per parent: the profile of the same data with every link between two tables, two
    columns and a parent's children removed. Generating from it is the deliberately
    weakened setting of the bench's self-test.
    """
    tables: Dict[str, Any] = {}
    for table in decl.tables:
        rows = len(real[table.name][table.key])
        columns: Dict[str, Any] = {}
        for column in table.columns:
            values = real[table.name][column.name]
            if column.kind in (KEY, FOREIGN_KEY, NUMBER):
                entry: Dict[str, Any] = {"domain": "number"}
                if column.kind != FOREIGN_KEY:
                    entry["metrics"] = {
                        "count": _metric("count/1", rows, rows),
                        "min": _metric("min/1", str(int(min(values))), rows),
                        "max": _metric("max/1", str(int(max(values))), rows),
                    }
                entry["statistics"] = []
                if column.kind == NUMBER:
                    entry["statistics"] = _number_statistics(
                        decl, real, table, column, drop_dependencies
                    )
                if column.kind == FOREIGN_KEY:
                    del entry["statistics"]
                columns[column.name] = entry
            else:
                columns[column.name] = {
                    "domain": "category",
                    "metrics": {"count": _metric("count/1", rows, rows)},
                    "statistics": _level_statistics(decl, real, table, column, drop_dependencies),
                }
        tables[table.name] = {"rowCount": rows, "columns": columns}
    document: Dict[str, Any] = {
        "_producer": "urn:example:fidelity-bench-profiler",
        "_schemaURL": SCHEMA_URL,
        "encoding": {"fractionalBits": 16, "rounding": "floor"},
        "disclosureRules": {"none": {}},
        "tables": tables,
    }
    if not drop_dependencies:
        document["relationships"] = [
            _relationship_statistic(decl, real, parent, child, key)
            for parent, child, key in decl.relationships
        ]
    else:
        document["relationships"] = []
    return document


def _level_statistics(
    decl: WorldDecl, real: World, table: TableDecl, column: ColumnDecl, drop: bool
) -> List[Dict[str, Any]]:
    """The column's own histogram, and with a dependency the histogram grouped by what it follows.

    The engine declares a column's levels from the ungrouped histogram, and draws the column
    given another from the grouped one.
    """
    values = [str(v) for v in real[table.name][column.name]]
    plain: Dict[str, Any] = {
        "definition": "levelHistogram/1",
        "levels": list(column.levels),
        "sampleSize": SAMPLE,
        "disclosure": "none",
        "groups": [_levels(values, column.levels)],
    }
    if not column.given_link or drop:
        return [plain]
    statistic: Dict[str, Any] = {
        "definition": "levelHistogram/1",
        "levels": list(column.levels),
        "sampleSize": SAMPLE,
        "disclosure": "none",
    }
    by = _parent_values(real, decl, table, column.given_link)
    key, parent_column = column.given_link.split(".", 1)
    parent = next(p for p, c, k in decl.relationships if c == table.name and k == key)
    statistic["groupByLink"] = {
        "parent": {"table": parent, "columns": [decl.table(parent).key]},
        "columns": [key],
        "column": parent_column,
    }
    statistic["groups"] = [
        _levels([v for v, b in zip(values, by, strict=True) if b == group], column.levels, group)
        for group in _groups(by)
    ]
    return [plain, statistic]


def _number_statistics(
    decl: WorldDecl, real: World, table: TableDecl, column: ColumnDecl, drop: bool
) -> List[Dict[str, Any]]:
    values = [int(v) for v in real[table.name][column.name]]
    edges = _edges(min(values), max(values), HISTOGRAM_BINS)
    statistic: Dict[str, Any] = {
        "definition": "marginalHistogram/1",
        "bins": [str(edge) for edge in edges],
        "sampleSize": SAMPLE,
        "disclosure": "none",
    }
    statistic["groups"] = [_histogram(values, edges)[1]]
    if not column.given or drop:
        return [statistic]
    by = [str(v) for v in real[table.name][column.given]]
    grouped = dict(statistic, groupBy=column.given)
    grouped["groups"] = [
        _histogram([v for v, b in zip(values, by, strict=True) if b == group], edges, group)[1]
        for group in _groups(by)
    ]
    return [statistic, grouped]


def _relationship_statistic(
    decl: WorldDecl, real: World, parent: str, child: str, key: str
) -> Dict[str, Any]:
    parents = list(real[parent][decl.table(parent).key])
    counted: Dict[Any, int] = {}
    for value in real[child][key]:
        counted[value] = counted.get(value, 0) + 1
    per_parent = [counted.get(value, 0) for value in parents]
    edges = _edges(0, max(per_parent), HISTOGRAM_BINS)
    plain: Dict[str, Any] = {
        "definition": "marginalHistogram/1",
        "bins": [str(edge) for edge in edges],
        "sampleSize": SAMPLE,
        "disclosure": "none",
        "groups": [_histogram(per_parent, edges)[1]],
    }
    statistics = [plain]
    # The children's own columns that follow a column of the parent need the parents' children
    # counted by that column, or the children's mix of classes would not be the real one.
    followed = sorted(
        {
            column.given_link.split(".", 1)[1]
            for column in decl.table(child).columns
            if column.given_link and column.given_link.split(".", 1)[0] == key
        }
    )
    for name in followed:
        by = [str(v) for v in real[parent][name]]
        grouped = dict(plain, groupBy=name)
        grouped["groups"] = [
            _histogram(
                [c for c, b in zip(per_parent, by, strict=True) if b == group], edges, group
            )[1]
            for group in _groups(by)
        ]
        statistics.append(grouped)
    return {
        "parent": {"table": parent, "columns": [decl.table(parent).key]},
        "child": {"table": child, "columns": [key]},
        "statistics": statistics,
    }


# ---------------------------------------------------------------------------
# The real rows of each world
# ---------------------------------------------------------------------------


def _pick(
    rng: np.random.Generator, levels: Sequence[str], weights: Sequence[float], n: int
) -> List[str]:
    probabilities = np.asarray(weights, dtype=np.float64)
    probabilities = probabilities / probabilities.sum()
    return [str(levels[i]) for i in rng.choice(len(levels), size=n, p=probabilities)]


def _normal_int(rng: np.random.Generator, mean: float, sd: float, low: int, high: int) -> int:
    return int(min(high, max(low, round(float(rng.normal(mean, sd))))))


def _children(
    rng: np.random.Generator, parent_ids: Sequence[int], rates: Sequence[float]
) -> List[int]:
    """One foreign key per child: each parent has Poisson(rate) children."""
    out: List[int] = []
    for parent_id, rate in zip(parent_ids, rates, strict=True):
        out.extend([parent_id] * int(rng.poisson(rate)))
    return out


GYM_PLANS = ("basic", "plus", "team")
GYM_AREAS = ("cardio", "pool", "studio", "weights")


def _gym(seed: int) -> World:
    rng = np.random.default_rng(seed)
    members = 1500
    member_id = list(range(1, members + 1))
    plan = _pick(rng, GYM_PLANS, (0.5, 0.3, 0.2), members)
    age = [_normal_int(rng, 42, 13, 18, 80) for _ in member_id]
    rate = {"basic": 2.0, "plus": 4.0, "team": 7.0}
    visit_member = _children(rng, member_id, [rate[p] for p in plan])
    plan_of = dict(zip(member_id, plan, strict=True))
    area_weights = {
        "basic": (0.35, 0.50, 0.05, 0.10),
        "plus": (0.25, 0.25, 0.25, 0.25),
        "team": (0.05, 0.10, 0.55, 0.30),
    }
    area = [_pick(rng, GYM_AREAS, area_weights[plan_of[m]], 1)[0] for m in visit_member]
    mean_minutes = {"cardio": 30, "pool": 45, "studio": 55, "weights": 70}
    minutes = [_normal_int(rng, mean_minutes[a], 8, 5, 120) for a in area]
    return {
        "member": {"member_id": member_id, "plan": plan, "age": age},
        "visit": {
            "visit_id": list(range(1, len(visit_member) + 1)),
            "member_id": visit_member,
            "area": area,
            "minutes": minutes,
        },
    }


LIBRARY_SIZES = ("large", "small")
LIBRARY_SECTIONS = ("adult", "child", "teen")
LIBRARY_FORMATS = ("audio", "ebook", "print")


def _library(seed: int) -> World:
    rng = np.random.default_rng(seed)
    branches = 150
    branch_id = list(range(1, branches + 1))
    size = _pick(rng, LIBRARY_SIZES, (0.4, 0.6), branches)
    patron_branch = _children(rng, branch_id, [30.0 if s == "large" else 15.0 for s in size])
    # A column drawn given a parent's column cannot itself be the column a child follows (the
    # engine draws a parent from its own levels), so the section does not follow the branch.
    section = _pick(rng, LIBRARY_SECTIONS, (0.6, 0.15, 0.25), len(patron_branch))
    age_range = {"adult": (25, 70), "child": (5, 12), "teen": (13, 19)}
    age = [int(rng.integers(age_range[s][0], age_range[s][1] + 1)) for s in section]
    patron_id = list(range(1, len(patron_branch) + 1))
    section_of = dict(zip(patron_id, section, strict=True))
    loan_patron = _children(
        rng, patron_id, [3.0 if section_of[p] == "adult" else 5.0 for p in patron_id]
    )
    format_weights = {"adult": (0.2, 0.3, 0.5), "child": (0.05, 0.05, 0.9), "teen": (0.1, 0.5, 0.4)}
    fmt = [_pick(rng, LIBRARY_FORMATS, format_weights[section_of[p]], 1)[0] for p in loan_patron]
    mean_days = {"audio": 21, "ebook": 14, "print": 28}
    days = [_normal_int(rng, mean_days[f], 4, 1, 60) for f in fmt]
    return {
        "branch": {"branch_id": branch_id, "size": size},
        "patron": {
            "patron_id": patron_id,
            "branch_id": patron_branch,
            "section": section,
            "age": age,
        },
        "loan": {
            "loan_id": list(range(1, len(loan_patron) + 1)),
            "patron_id": loan_patron,
            "format": fmt,
            "days": days,
        },
    }


GARDEN_SOILS = ("clay", "loam", "sand")
GARDEN_CROPS = ("bean", "beet", "kale", "squash")


def _garden(seed: int) -> World:
    rng = np.random.default_rng(seed)
    plots = 1000
    plot_id = list(range(1, plots + 1))
    soil = _pick(rng, GARDEN_SOILS, (0.3, 0.5, 0.2), plots)
    area = [int(min(80, max(2, round(float(rng.lognormal(2.8, 0.6)))))) for _ in plot_id]
    rate = {"clay": 3.0, "loam": 5.0, "sand": 2.0}
    planting_plot = _children(rng, plot_id, [rate[s] for s in soil])
    soil_of = dict(zip(plot_id, soil, strict=True))
    crop_weights = {
        "clay": (0.05, 0.1, 0.8, 0.05),
        "loam": (0.7, 0.1, 0.1, 0.1),
        "sand": (0.1, 0.7, 0.05, 0.15),
    }
    crop = [_pick(rng, GARDEN_CROPS, crop_weights[soil_of[p]], 1)[0] for p in planting_plot]
    mean_yield = {"bean": 12, "beet": 20, "kale": 8, "squash": 35}
    yield_kg = [_normal_int(rng, mean_yield[c], 3, 1, 60) for c in crop]
    return {
        "plot": {"plot_id": plot_id, "soil": soil, "area": area},
        "planting": {
            "planting_id": list(range(1, len(planting_plot) + 1)),
            "plot_id": planting_plot,
            "crop": crop,
            "yield_kg": yield_kg,
        },
    }


WORLDS: Tuple[WorldDecl, ...] = (
    WorldDecl(
        "gym",
        "member visits",
        (
            TableDecl(
                "member",
                (
                    ColumnDecl("member_id", KEY),
                    ColumnDecl("plan", CATEGORY, GYM_PLANS),
                    ColumnDecl("age", NUMBER),
                ),
            ),
            TableDecl(
                "visit",
                (
                    ColumnDecl("visit_id", KEY),
                    ColumnDecl("member_id", FOREIGN_KEY),
                    ColumnDecl("area", CATEGORY, GYM_AREAS, given_link="member_id.plan"),
                    ColumnDecl("minutes", NUMBER, given="area"),
                ),
            ),
        ),
        (("member", "visit", "member_id"),),
        _gym,
    ),
    WorldDecl(
        "library",
        "branch patrons and loans",
        (
            TableDecl(
                "branch",
                (
                    ColumnDecl("branch_id", KEY),
                    ColumnDecl("size", CATEGORY, LIBRARY_SIZES),
                ),
            ),
            TableDecl(
                "patron",
                (
                    ColumnDecl("patron_id", KEY),
                    ColumnDecl("branch_id", FOREIGN_KEY),
                    ColumnDecl("section", CATEGORY, LIBRARY_SECTIONS),
                    ColumnDecl("age", NUMBER, given="section"),
                ),
            ),
            TableDecl(
                "loan",
                (
                    ColumnDecl("loan_id", KEY),
                    ColumnDecl("patron_id", FOREIGN_KEY),
                    ColumnDecl("format", CATEGORY, LIBRARY_FORMATS, given_link="patron_id.section"),
                    ColumnDecl("days", NUMBER, given="format"),
                ),
            ),
        ),
        (("branch", "patron", "branch_id"), ("patron", "loan", "patron_id")),
        _library,
    ),
    WorldDecl(
        "garden",
        "plots and plantings",
        (
            TableDecl(
                "plot",
                (
                    ColumnDecl("plot_id", KEY),
                    ColumnDecl("soil", CATEGORY, GARDEN_SOILS),
                    ColumnDecl("area", NUMBER),
                ),
            ),
            TableDecl(
                "planting",
                (
                    ColumnDecl("planting_id", KEY),
                    ColumnDecl("plot_id", FOREIGN_KEY),
                    ColumnDecl("crop", CATEGORY, GARDEN_CROPS, given_link="plot_id.soil"),
                    ColumnDecl("yield_kg", NUMBER, given="crop"),
                ),
            ),
        ),
        (("plot", "planting", "plot_id"),),
        _garden,
    ),
)


def world_named(name: str) -> WorldDecl:
    for world in WORLDS:
        if world.name == name:
            return world
    raise KeyError(name)
