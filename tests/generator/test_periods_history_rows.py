# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A periodic emit reads the history's rows once per process, however many slices it is cut into.

A slice of periods holds pairs of versions all over the history, so each slice used to make nearly
every one of those rows again. The rows are now one table over the span of every held version
(:func:`~flux_engine.generator.periods.history_rows`), and a slice reads its pairs from it. These
tests count the calls that make history rows (a count of work, never a time) and compare the rows
a slice makes with the table and without it.
"""

from __future__ import annotations

import shutil
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator, List, Tuple

import pytest

from flux_engine.generator import handover, periods
from flux_engine.seam.projections import PeriodsEntry
from flux_engine.stages import pipeline

REPO_ROOT = Path(__file__).resolve().parents[2]
HISTORY = REPO_ROOT / "tests" / "fixtures" / "history-window"

pytestmark = pytest.mark.integration

Call = Tuple[Any, Any, Any]


def _copy(source: Path, tmp_path: Path) -> Path:
    target = tmp_path / source.name
    target.mkdir()
    for path in source.glob("*.yml"):
        shutil.copy2(path, target / path.name)
    return target


@pytest.fixture(autouse=True)
def _no_history_rows_kept() -> Iterator[None]:
    """A table built under a test's own cap or layout is not left for the next test's key."""
    periods.clear_layouts()
    handover.clear()
    yield
    periods.clear_layouts()
    handover.clear()


@pytest.fixture()
def periodic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> List[Any]:
    """The plan, layout and run root of the history world's periodic emit, as its slices got them."""
    noted: List[Any] = []
    real = periods._history_cells

    def noting(
        projection: Any, layout: Any, names: Any, entry: Any, versions: Any, root: Any
    ) -> Any:
        if not noted:
            noted.extend([layout, root])
        return real(projection, layout, names, entry, versions, root)

    monkeypatch.setattr(periods, "_history_cells", noting)
    result = pipeline.execute(_copy(HISTORY, tmp_path), scale=Decimal(5), jobs=1)
    plan = next(
        emit.plan
        for emit in result.emits
        if emit.plan is not None
        and emit.plan.projection is not None
        and isinstance(emit.plan.projection.entry, PeriodsEntry)
    )
    assert noted, "no slice of the periodic emit read the history"
    return [plan, *noted]


def _slices(layout: Any, parts: int) -> List[Tuple[int, int]]:
    total = layout.count
    cuts = [total * index // parts for index in range(parts + 1)]
    return [(low, high) for low, high in zip(cuts, cuts[1:], strict=False) if high > low]


def _history_calls(monkeypatch: pytest.MonkeyPatch, plan: Any) -> List[Call]:
    calls: List[Call] = []
    real = periods.generate_row_slice

    def counting(history: Any, start: int, stop: int, **kwargs: Any) -> Any:
        if history is plan.projection.history:
            calls.append((history, start, stop))
        return real(history, start, stop, **kwargs)

    monkeypatch.setattr(periods, "generate_row_slice", counting)
    return calls


@pytest.mark.usefixtures("memo_check_off")
def test_slices_of_one_emit_make_the_history_rows_once(
    periodic: List[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, layout, root = periodic
    cuts = _slices(layout, 6)
    assert len(cuts) > 2
    periods.clear_layouts()
    calls = _history_calls(monkeypatch, plan)

    for start, stop in cuts:
        periods.periods_rows(plan, layout, start, stop, root)

    assert len(calls) == 1, calls


@pytest.mark.usefixtures("memo_check_off")
def test_a_slice_makes_the_rows_it_makes_without_the_table(
    periodic: List[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, layout, root = periodic
    cuts = _slices(layout, 6)
    periods.clear_layouts()
    with_table = [periods.periods_rows(plan, layout, low, high, root) for low, high in cuts]

    periods.clear_layouts()
    monkeypatch.setattr(periods, "MOST_HELD_CELLS", 0)
    calls = _history_calls(monkeypatch, plan)
    without = [periods.periods_rows(plan, layout, low, high, root) for low, high in cuts]

    assert with_table == without
    assert len(calls) == len(cuts), "a history over the cap is read a slice at a time"


def test_the_table_is_what_a_pool_hands_its_workers(periodic: List[Any]) -> None:
    plan, layout, root = periodic
    periods.clear_layouts()

    with handover.recording() as tables:
        periods.warm_history_rows(plan, layout, root)

    held = tables["history rows"]
    assert len(held) == 1
    ((low, rows),) = held.values()
    live = [
        version
        for version in range(len(layout.first))
        if layout.first[version] <= layout.last[version]
    ]
    assert (low, low + len(rows)) == (live[0], live[-1] + 1)


@pytest.mark.usefixtures("memo_check_off")
def test_periodic_emits_over_one_history_with_one_span_share_the_table(
    periodic: List[Any],
) -> None:
    plan, layout, root = periodic
    other = replace(layout, entry=replace(layout.entry, emit="another_periodic_emit"))
    periods.clear_layouts()
    before = handover.builds().get("history rows", 0)

    first = periods.history_rows(plan.projection, layout, root)
    second = periods.history_rows(plan.projection, other, root)

    assert second is first
    assert handover.builds().get("history rows", 0) == before + 1


@pytest.mark.usefixtures("memo_check_off")
def test_workers_handed_a_table_over_the_cap_read_their_own_slices(
    periodic: List[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, layout, root = periodic
    cuts = _slices(layout, 6)
    periods.clear_layouts()
    expected = [periods.periods_rows(plan, layout, low, high, root) for low, high in cuts]

    periods.clear_layouts()
    monkeypatch.setattr(periods, "MOST_HELD_CELLS", 0)
    with handover.recording() as tables:
        periods.warm_history_rows(plan, layout, root)
    ((first, rows),) = tables["history rows"].values()
    assert (first, rows) == (0, ()), "the pool hands an empty table over the cap"

    periods.clear_layouts()
    handover.clear()
    handover.seed(tables)
    calls = _history_calls(monkeypatch, plan)
    got = [periods.periods_rows(plan, layout, low, high, root) for low, high in cuts]

    assert got == expected
    assert len(calls) == len(cuts), "a worker over the cap makes the rows of each slice itself"
