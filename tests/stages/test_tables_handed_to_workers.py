# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run with workers works each per-run table out once, in the process that starts its pool.

A counted layout, the entities per parent, a period or event layout, the sources of a projection,
the thresholds of a weighted pick and a version view each read a whole parent or a whole history.
Each worker used to work out every one its slices read, so a run at four jobs drew and read those
rows four times. The process that starts the pool now works each one out, as the first row that
reads it would, and hands it to the workers with the plans (:mod:`flux_engine.generator.handover`).

What is pinned, for a world with counted relationships and one with a history and its
projections: no worker works a table out itself, the process that starts the pool works out the
tables one job works out, and the bytes at four jobs are the bytes at one. A table that cannot be
pickled is left out of what the workers are handed, and the rest still goes.
"""

from __future__ import annotations

import pickle
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Dict

import pytest

from flux_engine.generator import handover, history, relations
from flux_engine.stages import _parallel as parallel
from flux_engine.stages import pipeline

from ._same_run import assert_same_emits
from ._workers import ask_the_workers
from .test_history_version_counts_run import _every_memo

REPO_ROOT = Path(__file__).resolve().parents[2]
COUNTS = REPO_ROOT / "tests" / "fixtures" / "counts-invoices"
HISTORY = REPO_ROOT / "tests" / "fixtures" / "history-window"


def _copy(source: Path, tmp_path: Path) -> Path:
    target = tmp_path / source.name
    target.mkdir()
    for path in source.glob("*.yml"):
        shutil.copy2(path, target / path.name)
    return target


def _fresh() -> None:
    """No table held from an earlier run: the largest counts are kept for the process's life."""
    _every_memo()
    history._LARGEST.clear()


def _built_since(before: Dict[str, int]) -> Dict[str, int]:
    now = handover.builds()
    return {
        memo: count - before.get(memo, 0)
        for memo, count in now.items()
        if count != before.get(memo, 0)
    }


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
@pytest.mark.usefixtures("memo_check_off")
@pytest.mark.parametrize(
    ("source", "scale"), [(COUNTS, 10), (HISTORY, 5)], ids=["counts", "history"]
)
def test_a_run_with_workers_works_each_table_out_once_and_makes_the_bytes_one_job_makes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: Path, scale: int
) -> None:
    bundle = _copy(source, tmp_path)
    _fresh()
    before = handover.builds()
    one = pipeline.execute(bundle, scale=Decimal(scale), jobs=1)
    built_by_one_job = _built_since(before)

    # Which tables each worker worked out itself.
    asked = ask_the_workers(monkeypatch, handover.builds)
    _fresh()
    before = handover.builds()
    four = pipeline.execute(bundle, scale=Decimal(scale), jobs=4)
    built_here = _built_since(before)

    assert any(emit.processes > 1 for emit in four.emits), "no emit went to the workers"
    assert asked and all(not found for found in asked), asked
    assert built_here == built_by_one_job
    assert_same_emits(four, one, plan=False)


@pytest.mark.unit
def test_a_table_that_cannot_be_pickled_is_left_out_and_the_rest_is_handed() -> None:
    tables: handover.Tables = {
        "kept": {("a",): (1, 2)},
        "mixed": {("b",): "plain", ("c",): lambda: None},
    }

    handed = pickle.loads(pickle.dumps(parallel._picklable(tables)))

    assert handed == {"kept": {("a",): (1, 2)}, "mixed": {("b",): "plain"}}


@pytest.mark.unit
def test_a_refusal_while_a_table_is_worked_out_is_left_to_the_slice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    primed = []

    def prime(plan: object, root: object) -> None:
        primed.append(plan)
        if plan == "refused":
            raise relations._refuse("a refusal the slice raises in its own order")
        handover.table("test tables", {}, 4, (plan,), lambda: plan)

    monkeypatch.setattr(parallel, "_prime", prime)
    monkeypatch.setattr(parallel, "_pairings", lambda emits, root: {})
    monkeypatch.setattr(parallel, "_chains", lambda emits, root: {})

    payload = parallel._payload({"a": ("refused", None), "b": ("fine", None)}, object())  # type: ignore[dict-item, arg-type]

    assert primed == ["refused", "fine"]
    assert pickle.loads(payload)[4] == {"test tables": {("fine",): "fine"}}


@pytest.mark.unit
@pytest.mark.usefixtures("memo_check_off")
def test_a_period_layout_is_pickled_and_loaded_with_its_predicates_compiled_again(
    tmp_path: Path,
) -> None:
    bundle = _copy(HISTORY, tmp_path)
    _fresh()
    with handover.recording() as tables:
        pipeline.execute(bundle, scale=Decimal(1), jobs=1)

    layouts = tables["period layouts"]
    assert layouts
    for layout in layouts.values():
        loaded = pickle.loads(pickle.dumps(layout))
        assert [kind.checked is not None for kind in loaded.kinds] == [
            kind.checked is not None for kind in layout.kinds
        ]
        assert type(loaded) is type(layout)
        assert len(pickle.loads(pickle.dumps(loaded)).kinds) == len(layout.kinds)
