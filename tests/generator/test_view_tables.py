# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A column of a parent that a slice of children names all over is worked out once and handed over.

A foreign key that picks parents at random names parent rows all over the parent, so every worker
that reads its own slice of children used to work out most of the parent's rows itself. The process
that starts the workers now works the column out for every row of the parent once
(:meth:`~flux_engine.generator.relations.RelationReader.warm_view`) and hands it over with the other
per-run tables, and a reader that holds the table reads it. These tests count the rows asked of the
parent (a count of work, never a time) and hold the values to what a reader without the table reads.
"""

from __future__ import annotations

import pickle
import shutil
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator, List, Tuple

import pytest

from flux_engine.generator import handover, relations
from flux_engine.generator.relations import ForeignKey, RelationReader
from flux_engine.stages import _parallel as parallel
from flux_engine.stages import pipeline

REPO_ROOT = Path(__file__).resolve().parents[2]
HISTORY = REPO_ROOT / "tests" / "fixtures" / "history-window"
INVOICES = REPO_ROOT / "tests" / "fixtures" / "counts-invoices"

pytestmark = pytest.mark.integration

#: The plan, its foreign key, the column of the parent it reads, and the run.
Case = Tuple[Any, ForeignKey, str, Any]


def _run(source: Path, tmp_path: Path) -> Any:
    target = tmp_path / source.name
    target.mkdir()
    for path in source.glob("*.yml"):
        shutil.copy2(path, target / path.name)
    return pipeline.execute(target, scale=Decimal(5), jobs=1)


def _drivers(result: Any) -> List[Tuple[Any, ForeignKey, str]]:
    found = []
    for emit in result.emits:
        plan = emit.plan
        if plan is None or plan.relations is None:
            continue
        for column, driver in plan.relations.drivers:
            if isinstance(driver, ForeignKey) and column in driver.from_columns:
                found.append((plan, driver, driver.target_of(column)))
    return found


@pytest.fixture(autouse=True)
def _nothing_kept() -> Iterator[None]:
    relations._VIEW_TABLES.clear()
    handover.clear()
    yield
    relations._VIEW_TABLES.clear()
    handover.clear()


@pytest.fixture()
def spread(tmp_path: Path) -> Case:
    """A foreign key of the history world that picks its parent rows at random."""
    result = _run(HISTORY, tmp_path)
    plan, driver, column = next(
        item
        for item in _drivers(result)
        if item[1].pick == "uniform" and item[1].parent.rows <= item[0].rows
    )
    return plan, driver, column, result.root


def _batches(monkeypatch: pytest.MonkeyPatch) -> List[int]:
    """The number of parent rows each call that works parent rows out was asked for."""
    asked: List[int] = []
    real = RelationReader._view_batch

    def counting(self: Any, view: Any, column: str, rows: List[int]) -> Any:
        asked.append(len(rows))
        return real(self, view, column, rows)

    monkeypatch.setattr(RelationReader, "_view_batch", counting)
    return asked


@pytest.mark.usefixtures("memo_check_off")
def test_the_table_holds_what_each_row_of_the_parent_reads(spread: Case) -> None:
    _, driver, column, root = spread
    reader = RelationReader(root)
    reader.warm_view(driver.parent, column)
    table = relations._VIEW_TABLES[reader._view_key(driver.parent, column)]

    plain = RelationReader(root)
    assert len(table) == driver.parent.rows
    assert list(table) == [
        plain.view_value(driver.parent, column, row) for row in range(driver.parent.rows)
    ]


@pytest.mark.usefixtures("memo_check_off")
def test_a_reader_that_holds_the_table_works_no_parent_row_out(
    spread: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, driver, column, root = spread
    rows = [3, 0, 3, driver.parent.rows - 1, 7]
    expected = RelationReader(root).view_values(driver.parent, column, rows)
    RelationReader(root).warm_view(driver.parent, column)
    asked = _batches(monkeypatch)

    found = RelationReader(root).view_values(driver.parent, column, rows)

    assert found == expected
    assert asked == []


@pytest.mark.usefixtures("memo_check_off")
def test_a_reader_with_no_table_works_out_the_rows_it_is_asked_for(
    spread: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, driver, column, root = spread
    asked = _batches(monkeypatch)

    RelationReader(root).view_values(driver.parent, column, [3, 0, 3, 7])

    assert asked == [3], "each distinct row once"


@pytest.mark.usefixtures("memo_check_off")
def test_priming_a_plan_works_the_column_of_a_random_pick_out_once(
    spread: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, driver, column, root = spread
    asked = _batches(monkeypatch)

    RelationReader(root).prime(plan)
    RelationReader(root).prime(plan)

    assert relations._VIEW_TABLES, "no table was worked out"
    assert asked.count(driver.parent.rows) == 1


@pytest.mark.usefixtures("memo_check_off")
def test_a_counted_pick_has_no_table(tmp_path: Path) -> None:
    result = _run(INVOICES, tmp_path)
    plan, driver, _ = next(item for item in _drivers(result) if item[1].pick == "counted")

    RelationReader(result.root).prime(plan)

    assert not relations._VIEW_TABLES


@pytest.mark.usefixtures("memo_check_off")
def test_a_parent_over_the_cap_has_no_table(spread: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    plan, driver, column, root = spread
    monkeypatch.setattr(relations, "MOST_VIEW_TABLE_ROWS", driver.parent.rows - 1)

    reader = RelationReader(root)
    reader.prime(plan)

    assert reader._view_key(driver.parent, column) not in relations._VIEW_TABLES


@pytest.mark.usefixtures("memo_check_off")
def test_a_parent_with_more_rows_than_its_children_has_no_table(spread: Case) -> None:
    plan, driver, column, root = spread
    fewer = replace(plan, rows=driver.parent.rows - 1)

    reader = RelationReader(root)
    reader.prime(fewer)

    assert reader._view_key(driver.parent, column) not in relations._VIEW_TABLES


@pytest.mark.usefixtures("memo_check_off")
def test_a_recording_notes_the_table_and_a_worker_handed_it_reads_it(
    spread: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, driver, column, root = spread
    rows = [5, 1, 5, driver.parent.rows - 2]
    expected = RelationReader(root).view_values(driver.parent, column, rows)
    with handover.recording() as noted:
        RelationReader(root).prime(plan)
    assert "view values" in noted
    sent = pickle.loads(pickle.dumps(noted))

    relations._VIEW_TABLES.clear()  # a worker is a process that never worked it out
    handover.seed(sent)
    asked = _batches(monkeypatch)
    found = RelationReader(root).view_values(driver.parent, column, rows)

    assert found == expected
    assert asked == []


@pytest.mark.usefixtures("memo_check_off")
def test_a_table_over_the_budget_is_not_handed_and_the_rows_are_still_read(
    spread: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, driver, column, root = spread
    monkeypatch.setattr(handover, "MOST_HANDED_BYTES", 16)
    with handover.recording() as noted:
        RelationReader(root).prime(plan)
    assert "view values" not in noted
    relations._VIEW_TABLES.clear()
    asked = _batches(monkeypatch)

    RelationReader(root).view_values(driver.parent, column, [2, 4])

    assert asked == [2]


@pytest.mark.usefixtures("memo_check_off")
def test_a_column_that_refuses_a_row_has_no_table_and_no_error(
    spread: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, driver, column, root = spread

    def refusing(self: Any, view: Any, name: str, rows: List[int]) -> Any:
        raise ValueError("a row nobody reads")

    monkeypatch.setattr(RelationReader, "_view_batch", refusing)

    RelationReader(root).warm_view(driver.parent, column)

    assert not relations._VIEW_TABLES


@pytest.mark.usefixtures("memo_check_off")
def test_a_projected_emit_has_the_columns_its_own_foreign_keys_name_worked_out(
    tmp_path: Path,
) -> None:
    result = _run(HISTORY, tmp_path)
    plan, driver, column = next(
        item
        for item in _drivers(result)
        if item[0].projection is not None
        and item[1].pick in relations._SPREAD_PICKS
        and item[1].parent.rows <= item[0].rows
    )

    parallel._prime(plan, result.root)

    key = RelationReader(result.root)._view_key(driver.parent, column)
    assert key in relations._VIEW_TABLES
