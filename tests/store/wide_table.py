# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A bundle whose one conditional weight table is as large as a test asks, written without ``init``.

``init`` builds a table as nested texts before it stores it, and a clique over a binned parent meets
the bound on a bundle file long before a stored table meets its own. This bundle is
``tests/fixtures/conditions`` with ``tier`` given ``plan`` and ``channel``, whose levels are as many
as *shape* says, and its table is a blob written straight into the bundle's store: the Simulation
holds the names of the levels and nothing for a cell.
"""

from __future__ import annotations

import shutil
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy
import yaml

from flux_engine.store import CLIQUE_TABLE, encode_clique_table, write_blob

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "conditions"
NAMESPACE = "com.agentics.flux/1"
SIMULATION = "sim-plans"
EXPOSE = "subscriptions"
#: Where the table is in the Simulation.
TABLE = f"/extensions/com.agentics.flux~11/emits/{EXPOSE}/fidelity/columns/tier/levelWeightsGiven"


def axes_of(shape: Sequence[int]) -> List[List[str]]:
    """The names of the levels on each axis, in code-point order: ``p000``, ``c000`` and ``t000`` up."""
    return [
        [f"{letter}{place:03d}" for place in range(size)]
        for letter, size in zip("pct", shape, strict=True)
    ]


def weights_of(shape: Sequence[int]) -> "numpy.ndarray[Any, Any]":
    """Weights from 1 to 999,999,999 (three places at scale 3), a function of *shape* alone."""
    return numpy.random.default_rng(3).integers(1, 10**9, size=tuple(shape), dtype="int64")


def _even(names: Sequence[str]) -> Dict[str, str]:
    """Shares of twelve places that add up to one, the first level taking what is left over."""
    each = (Decimal(1) / len(names)).quantize(Decimal("1E-12"), rounding=ROUND_FLOOR)
    first = Decimal(1) - each * (len(names) - 1)
    return {name: f"{first if place == 0 else each:f}" for place, name in enumerate(names)}


def wide_bundle(
    target: Path,
    shape: Tuple[int, int, int],
    *,
    rows: int = 400,
    parameters: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Path:
    """Write the bundle at *target* and return it. *parameters* is its register, or none is declared."""
    shutil.copytree(FIXTURE, target)
    axes = axes_of(shape)
    blob = write_blob(target / "store", CLIQUE_TABLE, encode_clique_table(weights_of(shape)))
    path = target / "simulation.flux.yml"
    document: Dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    namespace = document["extensions"][NAMESPACE]
    entry = namespace["emits"][EXPOSE]
    entry["rows"] = rows
    columns = entry["fidelity"]["columns"]
    columns["plan"] = {"levels": _even(axes[0])}
    columns["region"] = {"levels": {"APAC": "0.25", "EU": "0.75"}}
    columns["channel"] = {"levels": _even(axes[1])}
    columns["tier"] = {
        "given": ["plan", "channel"],
        "levelWeightsGiven": {"axes": axes, "scale": 3, "table": blob.as_document()},
    }
    columns["spend"] = {
        "range": {"min": "0", "max": "300"},
        "bins": ["0", "100", "300"],
        "binWeights": ["0.75", "0.25"],
    }
    if parameters is not None:
        namespace["parameters"] = [dict(entry) for entry in parameters]
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return target
