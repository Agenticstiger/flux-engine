# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A stored clique table is held within a bound of memory a cell (ADR 0021).

A load read a stored table as nested decimal texts and the generator read them as ``Decimal`` values:
188 bytes a cell at the peak. It now holds the array the blob has, eight bytes a cell, and spells a row
when a reader takes it. The limit on a table's cells is as it was (4,194,304): the parameter register
lists every cell, and does so the same for either form.

Pinned here: a table of four million cells, just under the limit, loads and is read for the generator
within sixteen bytes a cell, which includes the buffer the blob is read into; the old form, measured at
the same code path on a smaller table, takes more than ten times as much per cell; a row read by key
costs a row, not the table.
"""

from __future__ import annotations

import gc
import random
import tracemalloc
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy
import pytest

from flux_engine.generator import statistics
from flux_engine.seam.stored_tables import restore_stored_tables
from flux_engine.store import CLIQUE_TABLE, MEDIA_TYPES, encode_clique_table, write_blob
from flux_engine.store.dense import DenseRows
from flux_engine.store.weights import rebuild

pytestmark = pytest.mark.slow

#: The cells one load restores: a 32 MiB blob of eight bytes a cell.
LIMIT = 4_194_304
BOUND = 16  # bytes a cell


def _axes(shape: Tuple[int, ...]) -> List[List[str]]:
    return [[f"v{depth}-{place}" for place in range(size)] for depth, size in enumerate(shape)]


def _stored(tmp_path: Path, shape: Tuple[int, ...]) -> Tuple[Dict[str, Any], List[List[str]]]:
    """Documents that hold one stored table of *shape*, its blob in the store of *tmp_path*."""
    array = numpy.random.default_rng(3).integers(1, 1000, size=shape, dtype="int64")
    body = encode_clique_table(array)
    del array
    descriptor = write_blob(tmp_path / "store", CLIQUE_TABLE, body).as_document()
    del body
    axes = _axes(shape)
    form = {"axes": axes, "scale": 2, "table": descriptor}
    documents = {
        "sim": {"kind": "Simulation", "extensions": {"x": {"c": {"levelWeightsGiven": form}}}}
    }
    return documents, axes


def _read(documents: Dict[str, Any], tmp_path: Path, given: List[str]) -> Any:
    restored, _ = restore_stored_tables(documents, tmp_path)
    node = restored["sim"]["extensions"]["x"]["c"]["levelWeightsGiven"]
    block = {"given": given if len(given) > 1 else given[0], "levelWeightsGiven": node}
    return statistics._read_conditional(block, "own", None, None, (*given, "own"))[4]


def _peak(work: Any) -> Tuple[int, Any]:
    gc.collect()
    tracemalloc.start()
    try:
        result = work()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return peak, result


def test_a_table_just_under_the_limit_is_loaded_and_read_within_sixteen_bytes_a_cell(
    tmp_path: Path,
) -> None:
    shape = (400, 100, 100)
    cells = shape[0] * shape[1] * shape[2]
    assert 3 * LIMIT // 4 < cells <= LIMIT
    assert cells * 8 <= MEDIA_TYPES[CLIQUE_TABLE].cap
    documents, axes = _stored(tmp_path, shape)

    def work() -> Tuple[int, float]:
        rows = _read(documents, tmp_path, ["g0", "g1"])
        assert isinstance(rows, DenseRows) and len(rows) == shape[0] * shape[1]
        picks = random.Random(5)
        total = 0
        for _ in range(500):
            key = f'["{picks.choice(axes[0])}","{picks.choice(axes[1])}"]'
            total += len(rows[key])
        return total, 0.0

    peak, (total, _) = _peak(work)
    assert total == 500 * shape[2]
    assert peak <= BOUND * cells, f"{peak / cells:.1f} bytes a cell"


def test_the_old_form_takes_more_than_ten_times_the_memory_a_cell() -> None:
    shape = (50, 100, 100)  # 500,000 cells
    cells = shape[0] * shape[1] * shape[2]
    axes = _axes(shape)
    array = numpy.random.default_rng(3).integers(1, 1000, size=shape, dtype="int64")

    def nested() -> Any:
        table = rebuild(axes, 2, array, binned=False)
        flat = statistics._flatten(table, 2, "own", "levelWeightsGiven")
        return statistics._read_level_weights_given(flat, "own")

    from flux_engine.store.dense import DenseTable

    def dense() -> Any:
        rows = DenseTable(axes, 2, array, binned=False).rows()
        for key in list(rows)[:50]:
            rows[key]
        return rows

    old, _ = _peak(nested)
    new, _ = _peak(dense)
    assert old >= 60 * cells, f"{old / cells:.1f} bytes a cell for the nested form"
    assert new * 10 <= old, f"{new / cells:.2f} against {old / cells:.1f} bytes a cell"
