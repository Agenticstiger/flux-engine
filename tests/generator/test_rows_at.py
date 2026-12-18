# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Rows made together, for any row numbers, are the rows their one-row slices make.

A rule that follows a link reads the parent's final row (ADR 0022 section 3), a pure function of
the plan, the root and the row. Made by a slice of its own, each such row pays the column pass's
fixed cost; :func:`~flux_engine.generator.rows.generate_rows_at` makes many at once, in one column
pass over row numbers that need not lie side by side, and
:meth:`~flux_engine.generator.relations.RelationReader.final_rows` keeps them. These tests hold the
rows made together to the rows of the slices, row for row, and count the one-row slices a read
still makes (a count of work done, never a time).
"""

from __future__ import annotations

import gc
import weakref
from typing import Any, List, Tuple

import pytest

from flux_engine.core import kernel2
from flux_engine.generator import columns, relations
from flux_engine.generator.relations import RelationReader
from flux_engine.generator.rows import generate_rows, generate_rows_at
from tests.stages.test_parallel_repeated_work import single_row_slices  # noqa: F401

from .test_dependencies import TICKET, star_plans, star_with
from .test_dependencies import root_for as dep_root
from .test_parent_rows import _chain_given_plan

pytestmark = pytest.mark.unit

VERSION = kernel2.SEED_TREE_VERSION


def test_rows_made_together_are_the_rows_of_their_slices_in_any_order() -> None:
    plan = _chain_given_plan(VERSION)
    assert plan.rules is not None and plan.rules.order
    root = dep_root(VERSION)
    expected = generate_rows(plan, root=root)
    numbers = [250, 3, 41, 42, 199, 0, plan.rows - 1]

    assert generate_rows_at(plan, numbers, root=root) == tuple(expected[i] for i in numbers)


def test_related_rows_made_together_are_the_rows_of_their_slices() -> None:
    plans = star_plans(star_with(TICKET), version=VERSION)
    root = dep_root(VERSION)
    for expose_id in ("store_sales", "store_returns", "item"):
        plan = plans[expose_id]
        expected = generate_rows(plan, root=root)
        numbers = list(range(plan.rows - 1, -1, -7))
        made = generate_rows_at(plan, numbers, root=root)
        assert made == tuple(expected[i] for i in numbers), expose_id


def test_rows_a_failed_pass_does_not_make_are_left_to_their_slices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = _chain_given_plan(VERSION)
    root = dep_root(VERSION)
    expected = generate_rows(plan, root=root)

    def refusing(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("a column this pass meets an error in")

    monkeypatch.setattr(columns, "column_rows_at", refusing)
    assert generate_rows_at(plan, [1, 2], root=root) is None
    reader = RelationReader(root)
    reader.final_rows(plan, [1, 2, 3])
    # Nothing was kept, so each row is made by its own slice when it is read.
    assert [reader.final_row(plan, row) for row in (1, 2, 3)] == list(expected[1:4])


def test_rows_made_ahead_are_kept_and_read_without_a_slice_each(
    monkeypatch: pytest.MonkeyPatch, single_row_slices: List[Tuple[str, int]]  # noqa: F811
) -> None:
    # A parent larger than what a run keeps of it, so it is not made whole.
    monkeypatch.setattr(relations, "_FINALS_KEPT", 64)
    plan = _chain_given_plan(VERSION)
    assert plan.rows > relations._FINALS_KEPT
    root = dep_root(VERSION)
    expected = generate_rows(plan, root=root)
    relations._finals_store().clear()
    reader = RelationReader(root)

    reader.final_rows(plan, [5, 17, 200, 17, 5])
    assert [reader.final_row(plan, row) for row in (200, 5, 17)] == [
        expected[200],
        expected[5],
        expected[17],
    ]
    assert single_row_slices == []

    # At most what a run keeps is made, and the lowest rows asked for are the ones made.
    reader.final_rows(plan, range(100, 300))
    kept = relations._finals_of(root, plan)
    assert len(kept) <= relations._FINALS_KEPT
    assert all(kept[row] == expected[row] for row in kept)


def test_the_stream_tables_kept_for_a_root_do_not_keep_the_root_alive() -> None:
    """A table holds its root: the roots a thread has seen stay few, and an old one can go."""
    first = dep_root(kernel2.SEED_TREE_VERSION, seed=1)
    gone = weakref.ref(first)
    RelationReader(first).streams("sim", "expose")
    del first
    for seed in range(2, 2 + 2 * relations._STREAMS_ROOTS_KEPT):
        RelationReader(dep_root(kernel2.SEED_TREE_VERSION, seed=seed)).streams("sim", "expose")
    gc.collect()
    assert gone() is None
    assert len(relations._STREAMS_HERE.store) <= relations._STREAMS_ROOTS_KEPT
