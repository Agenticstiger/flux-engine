# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Recovery test for noisy cliques: a stated junction tree of three cliques, read and drawn.

A garden's plantings. The model is a junction tree of three cliques of three columns over five
categorical columns, ``(bed, soil, plant)``, ``(soil, plant, season)`` and
``(plant, season, watering)``. The committed records are drawn by NumPy from
``P(bed, soil, plant) P(season | soil, plant) P(watering | plant, season)``, stated parameters and
never real data (ADR 0003). The profile carries each clique's counts of the committed records and
nothing else about the columns; ``init`` reads them and a run draws D' from the bundle.

Pass criteria:

* each clique's table in D' sits within three one-sample sampling distances of the committed
  table, because D' is drawn from those tables, which agree on every column they share;
* the tables off the cliques, ``(bed, season)``, ``(bed, watering)``, ``(soil, watering)`` and the
  table of all five columns, sit within three two-sample distances, because the committed records
  follow the junction tree only up to their own sampling noise;
* the fixture discriminates: drawn with a separator dropped (``season`` given ``plant`` alone), or
  with every column independent, the clique tables would move by more than three two-sample
  distances, so a sampler that lost a separator fails the first criterion.

The private-pgm tests check the same shape, a mean total variation over the cliques of a known
model, at fixed tolerances; here each bound is the expected sampling distance at the sizes drawn.
"""

from __future__ import annotations

import json
import math
from itertools import product
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple

import numpy as np
import pytest

from flux_engine.stages.run import run
from tests.accuracy.harness.record import ResultLog
from tests.accuracy.harness.tier import Tier
from tests.bundles import init_from_texts

FAMILY = "recovery"
SPREAD = 3.0
SCHEMA = "https://agenticstiger.github.io/flux/engine/spec/profile/1-4-0/FluxProfile.json"
NAMES = ("garden.fluid.yaml", "garden.profile.json")

LEVELS: Dict[str, Tuple[str, ...]] = {
    "bed": ("north", "south", "west"),
    "soil": ("clay", "loam"),
    "plant": ("bean", "kale", "leek"),
    "season": ("autumn", "spring"),
    "watering": ("daily", "rarely", "weekly"),
}
COLUMNS = tuple(LEVELS)

CONTRACT = (
    """\
fluidVersion: "0.7.7"
kind: DataProduct
id: garden.plantings
name: Garden plantings
metadata:
  owner:
    team: garden-team
exposes:
  - exposeId: planting
    kind: table
    binding:
      platform: local
      format: parquet
      location: { path: ./out/planting.parquet }
    contract:
      schema:
        - { name: planting_id, type: INT, required: true }
"""
    + "".join(
        f"        - {{ name: {name}, type: \"enum({','.join(repr(level) for level in levels)})\", "
        "required: true }\n"
        for name, levels in LEVELS.items()
    )
    + """\
    semantics:
      entities:
        - { name: planting, type: primary, expr: planting_id }
"""
)

# The stated model, as conditionals in level order.
BED = (0.5, 0.3, 0.2)
CLAY_GIVEN_BED = (0.8, 0.3, 0.5)
PLANT_GIVEN_BED_SOIL: Dict[Tuple[str, str], Tuple[float, float, float]] = {
    ("north", "clay"): (0.6, 0.3, 0.1),
    ("north", "loam"): (0.2, 0.3, 0.5),
    ("south", "clay"): (0.3, 0.5, 0.2),
    ("south", "loam"): (0.1, 0.2, 0.7),
    ("west", "clay"): (0.5, 0.1, 0.4),
    ("west", "loam"): (0.3, 0.4, 0.3),
}
# Given the plant, the soil turns the season round, so the separator (soil, plant) is needed.
SPRING_GIVEN_SOIL_PLANT: Dict[Tuple[str, str], float] = {
    ("clay", "bean"): 0.85,
    ("clay", "kale"): 0.3,
    ("clay", "leek"): 0.6,
    ("loam", "bean"): 0.2,
    ("loam", "kale"): 0.75,
    ("loam", "leek"): 0.15,
}
WATERING_GIVEN_PLANT_SEASON: Dict[Tuple[str, str], Tuple[float, float, float]] = {
    ("bean", "autumn"): (0.2, 0.5, 0.3),
    ("bean", "spring"): (0.7, 0.1, 0.2),
    ("kale", "autumn"): (0.1, 0.3, 0.6),
    ("kale", "spring"): (0.4, 0.4, 0.2),
    ("leek", "autumn"): (0.5, 0.2, 0.3),
    ("leek", "spring"): (0.1, 0.6, 0.3),
}
CLIQUES: Tuple[Tuple[str, str, str], ...] = (
    ("bed", "soil", "plant"),
    ("soil", "plant", "season"),
    ("plant", "season", "watering"),
)
OFF_CLIQUES: Tuple[Tuple[str, ...], ...] = (
    ("bed", "season"),
    ("bed", "watering"),
    ("soil", "watering"),
    COLUMNS,
)

Row = Tuple[str, ...]


def _draw(rng: np.random.Generator, weights: Sequence[float], levels: Sequence[str]) -> str:
    return str(levels[int(rng.choice(len(levels), p=np.asarray(weights) / sum(weights)))])


def _committed(k: int, seed: int) -> List[Row]:
    """*k* records drawn from the junction tree, in column order."""
    rng = np.random.default_rng(seed)
    rows: List[Row] = []
    for _ in range(k):
        bed = _draw(rng, BED, LEVELS["bed"])
        clay = CLAY_GIVEN_BED[LEVELS["bed"].index(bed)]
        soil = _draw(rng, (clay, 1 - clay), LEVELS["soil"])
        plant = _draw(rng, PLANT_GIVEN_BED_SOIL[(bed, soil)], LEVELS["plant"])
        spring = SPRING_GIVEN_SOIL_PLANT[(soil, plant)]
        season = _draw(rng, (1 - spring, spring), LEVELS["season"])
        watering = _draw(rng, WATERING_GIVEN_PLANT_SEASON[(plant, season)], LEVELS["watering"])
        rows.append((bed, soil, plant, season, watering))
    return rows


def _counts(rows: Sequence[Row], columns: Sequence[str]) -> Dict[Tuple[str, ...], int]:
    """A full grid of counts over *columns*, empty cells included, in row-major level order."""
    positions = [COLUMNS.index(name) for name in columns]
    grid = {key: 0 for key in product(*(LEVELS[name] for name in columns))}
    for row in rows:
        grid[tuple(row[position] for position in positions)] += 1
    return grid


def _profile(committed: Sequence[Row]) -> Dict[str, Any]:
    """The three cliques' counts of *committed*, released as the profile's only statistics."""
    noise = {"mechanism": "gaussian", "scale": "2.24", "privacyLoss": {"rho": "0.1"}}
    cliques = [
        {
            "definition": "cliqueMarginal/1",
            "columns": list(columns),
            "levels": [list(LEVELS[name]) for name in columns],
            "noisyCounts": [str(count) for count in _counts(committed, columns).values()],
            "noise": dict(noise),
        }
        for columns in CLIQUES
    ]
    return {
        "_producer": "https://example.invalid/profiler",
        "_schemaURL": SCHEMA,
        "encoding": {"fractionalBits": 16, "rounding": "floor"},
        "disclosureRules": {"noisy": {}},
        "privacy": {
            "measure": "zeroConcentratedDP",
            "privacyLoss": {"rho": "0.3"},
            "privacyUnit": {"expose": "planting"},
            "publicStructure": True,
        },
        "tables": {
            "planting": {
                "columns": {
                    "planting_id": {"domain": "number"},
                    **{name: {"domain": "category"} for name in COLUMNS},
                },
                "cliques": cliques,
            }
        },
    }


def _generated(root: Path, committed: Sequence[Row], seed: int) -> List[Row]:
    """D': ``init`` from the cliques' counts, then a run at *seed*, read back in column order."""
    result = init_from_texts(root, CONTRACT, _profile(committed), NAMES)
    assert result.exit_code == 0, result.stderr
    simulation = root / "bundle" / "simulation.flux.yml"
    text = simulation.read_text(encoding="utf-8")
    assert text.count("  seed: 42\n") == 1
    simulation.write_text(text.replace("  seed: 42\n", f"  seed: {seed}\n"), encoding="utf-8")
    outcome = run(root / "bundle", state_dir=root / "state", profile=root / NAMES[1])
    assert outcome.success, outcome.stderr + outcome.stdout
    emitted = next((root / "state").glob("runs/*/emits/planting.ndjson"))
    return [
        tuple(str(value) for value in json.loads(line)[1:])
        for line in emitted.read_text(encoding="utf-8").splitlines()
    ]


def _tv(committed: Mapping[Any, int], other: Mapping[Any, float]) -> float:
    """Total variation between two tables over the same cells, each made a distribution."""
    first, second = sum(committed.values()), sum(other.values())
    return 0.5 * sum(abs(committed[key] / first - other[key] / second) for key in committed)


def _expected(committed: Mapping[Any, int], *inverse_sizes: float) -> float:
    """The expected total variation of sampling noise at the given sizes, cell by cell.

    The formula of ``tests.accuracy.fidelity.contracts.expected_total_variation``, kept here so
    the module needs NumPy alone: that one's module imports scipy, which only the ``accuracy``
    group installs, and this test runs in every environment.
    """
    total = sum(committed.values())
    spread = sum(inverse_sizes)
    return 0.5 * sum(
        math.sqrt(2 / math.pi) * math.sqrt((c / total) * (1 - c / total) * spread)
        for c in committed.values()
    )


def _separator_dropped(committed: Sequence[Row]) -> Dict[Tuple[str, ...], float]:
    """The table of (soil, plant, season) were season drawn given plant alone."""
    pairs = _counts(committed, ("soil", "plant"))
    seasons = _counts(committed, ("plant", "season"))
    plants = _counts(committed, ("plant",))
    return {
        (soil, plant, season): pairs[(soil, plant)] * seasons[(plant, season)] / plants[(plant,)]
        for soil, plant, season in product(LEVELS["soil"], LEVELS["plant"], LEVELS["season"])
    }


def _independent(committed: Sequence[Row], columns: Sequence[str]) -> Dict[Tuple[str, ...], float]:
    """The table over *columns* were every column drawn from its own margin."""
    margins = [_counts(committed, (name,)) for name in columns]
    total = len(committed)
    return {
        key: total
        * math.prod(margin[(level,)] / total for margin, level in zip(margins, key, strict=True))
        for key in product(*(LEVELS[name] for name in columns))
    }


@pytest.fixture(scope="module")
def recovery(tier: Tier, tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    k = tier.pick(pr=5_000, nightly=50_000)
    committed = _committed(k, tier.seed("clique-recovery", "committed"))
    seed = tier.seed("clique-recovery", "generator") % (1 << 31)
    drawn = _generated(tmp_path_factory.mktemp("clique-recovery"), committed, seed)
    return {"k": k, "seed": seed, "committed": committed, "drawn": drawn}


def _name(columns: Sequence[str]) -> str:
    return "-".join(columns)


def test_a_run_recovers_every_table_of_a_three_clique_junction_tree(
    recovery: Dict[str, Any], accuracy_log: ResultLog
) -> None:
    k, committed, drawn = recovery["k"], recovery["committed"], recovery["drawn"]
    n = len(drawn)
    assert n == k
    scores: Dict[str, float] = {}
    bounds: Dict[str, float] = {}
    for columns in CLIQUES + OFF_CLIQUES:
        table = _counts(committed, columns)
        sizes = (1 / n,) if columns in CLIQUES else (1 / k, 1 / n)
        bounds[_name(columns)] = SPREAD * _expected(table, *sizes)
        scores[_name(columns)] = _tv(table, _counts(drawn, columns))
    two_sample = {
        _name(columns): SPREAD * _expected(_counts(committed, columns), 1 / k, 1 / n)
        for columns in CLIQUES
    }
    defects = {
        "separator-dropped": _tv(_counts(committed, CLIQUES[1]), _separator_dropped(committed)),
        **{
            f"independent.{_name(columns)}": _tv(
                _counts(committed, columns), _independent(committed, columns)
            )
            for columns in CLIQUES
        },
    }
    discriminates = defects["separator-dropped"] > two_sample[_name(CLIQUES[1])] and all(
        defects[f"independent.{_name(columns)}"] > two_sample[_name(columns)] for columns in CLIQUES
    )
    within = {name: scores[name] <= bounds[name] for name in scores}
    accuracy_log.record(
        family=FAMILY,
        case="engine-three-clique-junction-tree",
        criterion=(
            "a run from three cliques' counts: TV <= 3 x one-sample distance on each clique, "
            "3 x two-sample distance off them"
        ),
        passed=discriminates and all(within.values()),
        seed=recovery["seed"],
        n=n,
        metrics={
            "committedRecords": k,
            **{f"tv.{name}": score for name, score in scores.items()},
            **{f"bound.{name}": bound for name, bound in bounds.items()},
            **{f"defect.{name}": score for name, score in defects.items()},
        },
    )
    assert discriminates, (defects, two_sample)
    for name in scores:
        assert within[name], (name, scores[name], bounds[name])
