# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A cell drawn on its own reads its row of a stored weight table without spelling it again.

A stored table is held as its array, and a row is spelled when the generator reads it. A column the
column path leaves to the per-row path reads its row once for each cell, so a row spelled at each
read makes that draw several times slower. Pinned here, by counting the rows spelled and not by a
clock, under both kernels, for a level table and a binned one: the cells of one given level spell its
row once; over more given levels than are kept, a row is spelled again only after it was dropped.
"""

from __future__ import annotations

from typing import Any, List, Tuple

import numpy
import pytest

from flux_engine.core import kernel2
from flux_engine.core.seedtree import derive_root, digest_bytes
from flux_engine.generator import columns
from flux_engine.generator.rows import (
    GENERATOR_VERSION,
    GENERATOR_VERSION_2,
    build_plan,
    generate_rows,
)
from flux_engine.store import dense
from flux_engine.store.weights import rebuild

from .conftest import SIM_ID, H, expose_from_schema, fidelity

pytestmark = pytest.mark.unit

ROWS = 200


def _planned(levels: List[str], table: Any, version: str, *, binned: bool) -> Tuple[Any, Any]:
    """A plan of ``g`` and of a column drawn given it from *table*, and the root to draw it with."""
    declared: Any = {"g": {"levels": {level: str(1 / len(levels)) for level in levels}}}
    if binned:
        declared["own"] = {"range": {"min": "0", "max": "3"}, "bins": ["0", "1", "2", "3"]}
    else:
        declared["own"] = {}
    declared["own"].update(
        {"given": "g", "binWeightsGiven" if binned else "levelWeightsGiven": table}
    )
    plan = build_plan(
        expose_from_schema(
            [
                {"name": "g", "type": "STRING"},
                {"name": "own", "type": "DECIMAL(18,2)" if binned else "STRING"},
            ]
        ),
        sim_id=SIM_ID,
        seam_digest=H,
        rows=ROWS,
        fidelity=fidelity(declared),
        generator_version=version,
    )
    root = (
        derive_root(digest_bytes(H), 42, seed_tree_version=kernel2.SEED_TREE_VERSION)
        if version == GENERATOR_VERSION_2
        else derive_root(digest_bytes(H), 42)
    )
    return plan, root


@pytest.mark.parametrize("binned", [False, True])
@pytest.mark.parametrize("version", [GENERATOR_VERSION, GENERATOR_VERSION_2])
@pytest.mark.parametrize(("given", "kept"), [(1, 1024), (8, 1024), (8, 3)])
def test_a_row_is_spelled_once_for_the_cells_drawn_from_it(
    given: int, kept: int, version: str, binned: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    levels = [f"g{place}" for place in range(given)]
    axes = [levels, ["0", "1", "2"] if binned else ["north", "south", "west"]]
    array = numpy.arange(1, 3 * given + 1, dtype="int64").reshape(given, 3)
    monkeypatch.setattr(dense, "MOST_ROWS_KEPT", kept)
    # every cell on its own, as a linked given or a weighted pick is drawn under kernel 0.2.0
    monkeypatch.setattr(columns, "column_rows", lambda *args: None)

    plan, root = _planned(levels, rebuild(axes, 0, array, binned=binned), version, binned=binned)
    expected = generate_rows(plan, root=root)
    spelled: List[Tuple[int, ...]] = []
    row = dense.DenseTable.row

    def counted(self: dense.DenseTable, places: Tuple[int, ...]) -> List[int]:
        spelled.append(places)
        return row(self, places)

    monkeypatch.setattr(dense.DenseTable, "row", counted)
    plan, root = _planned(
        levels, dense.DenseTable(axes, 0, array, binned=binned).nested(), version, binned=binned
    )
    rows = plan.columns[1].statistics
    held = list((rows.bin_weights_given if binned else rows.level_weights_given)._kept)
    missed = len(held)  # planning a level column reads its first row
    drawn = generate_rows(plan, root=root)
    assert drawn == expected

    # the rows a store of *kept* rows misses, the oldest dropped first, over the levels drawn
    for level, _ in drawn:
        if level not in held:
            missed += 1
            held = [*held, level][-kept:]
    assert {level for level, _ in drawn} == set(levels)
    assert len(spelled) == missed
    if kept >= given:
        assert missed == given
    else:
        assert given < missed < ROWS
