# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A summary over children makes the child rows of the parents a call sets, and no others.

A summary reads its children a chunk of rows at a time, and a chunk used to run to a multiple of
the chunk size whatever the call's parents were, so two slices that met inside a chunk each made it
whole and the work grew with the number of slices. A chunk now stops where the call's own parents'
children stop. These tests count the child rows a set of slices makes (a count of work, never a
time) and hold the rows to what one call over the whole expose makes.
"""

from __future__ import annotations

import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator, List, Tuple

import pytest

from flux_engine.generator import rows as rows_module
from flux_engine.generator import rules
from flux_engine.stages import pipeline

REPO_ROOT = Path(__file__).resolve().parents[2]
INVOICES = REPO_ROOT / "tests" / "fixtures" / "counts-invoices"

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def invoices(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Tuple[Any, Any, Any]]:
    """The invoice plan (the parent), its line plan (the child) and the run root."""
    target = tmp_path_factory.mktemp("invoices") / INVOICES.name
    target.mkdir()
    for path in INVOICES.glob("*.yml"):
        shutil.copy2(path, target / path.name)
    result = pipeline.execute(target, scale=Decimal(5), jobs=1)
    plans = {emit.plan.expose.expose_id: emit.plan for emit in result.emits if emit.plan}
    assert plans["invoice_line"].rows > 2 * rules._CHILD_CHUNK, "the lines span several chunks"
    yield plans["invoice"], plans["invoice_line"], result.root


def _child_rows_made(monkeypatch: pytest.MonkeyPatch, child: Any) -> List[Tuple[int, int]]:
    """Every run of rows of *child* that a summary asks the row maker for."""
    made: List[Tuple[int, int]] = []
    real = rows_module.generate_row_slice

    def counting(plan: Any, start: int, stop: int, **kwargs: Any) -> Any:
        if plan is child:
            made.append((start, stop))
        return real(plan, start, stop, **kwargs)

    monkeypatch.setattr(rows_module, "generate_row_slice", counting)
    return made


def _cuts(total: int, parts: int) -> List[Tuple[int, int]]:
    edges = [total * index // parts for index in range(parts + 1)]
    return [(low, high) for low, high in zip(edges, edges[1:], strict=False) if high > low]


@pytest.mark.parametrize("parts", [2, 4, 7])
def test_slices_of_the_parent_make_each_child_row_once(
    invoices: Tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch, parts: int
) -> None:
    parent, child, root = invoices
    made = _child_rows_made(monkeypatch, child)

    for low, high in _cuts(parent.rows, parts):
        rows_module.generate_row_slice(parent, low, high, root=root)

    assert sum(stop - start for start, stop in made) == child.rows, made


def test_a_slice_makes_the_rows_one_call_over_the_whole_expose_makes(
    invoices: Tuple[Any, Any, Any],
) -> None:
    parent, _, root = invoices
    whole = rows_module.generate_row_slice(parent, 0, parent.rows, root=root)

    pieces: List[Any] = []
    for low, high in _cuts(parent.rows, 5):
        pieces.extend(rows_module.generate_row_slice(parent, low, high, root=root))

    assert tuple(pieces) == tuple(whole)


def test_a_chunk_never_reaches_past_the_rows_of_the_parents_a_call_sets(
    invoices: Tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    parent, child, root = invoices
    made = _child_rows_made(monkeypatch, child)
    low, high = _cuts(parent.rows, 3)[1]

    rows_module.generate_row_slice(parent, low, high, root=root)

    reader = rules._Pass(parent, root).reader()
    first = reader.children_of(child, "invoice", low).start
    last = reader.children_of(child, "invoice", high - 1).stop
    assert made, "the call summarised no child rows"
    assert min(start for start, _ in made) >= first
    assert max(stop for _, stop in made) <= last


def test_a_row_outside_the_span_is_still_read(
    invoices: Tuple[Any, Any, Any],
) -> None:
    """The span decides how much a chunk makes, never which rows can be read."""
    parent, child, root = invoices
    context = rules._Pass(parent, root)
    context.span = (0, 1)
    context.children(0, "invoice_line", "invoice")  # notes the span of the first parent
    far = child.rows - 1

    followed = context.child(child, far)

    expected = rows_module.generate_row_slice(child, far, far + 1, root=root)[0]
    assert followed._values == tuple(expected)
