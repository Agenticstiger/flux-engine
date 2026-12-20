# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A parent emit made whole in a run's own process keeps the lifetimes its children read.

The chain of four related tables with dates (``tests/fixtures/temporal``) is run with the tables
kept and with none kept, and the emits and the counts a tally keeps must agree: at one job, where
every parent is made whole here, under ``--shard``, where a parent is made only in part, and with
workers, which make slices. The tests count the parent rows a child makes for itself (a count of
work, never a time), and the memo check builds every table found again the child's way.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pytest

from flux_engine.core.kernels import KERNEL_V2
from flux_engine.generator import datearrays, lifetimes, memo_check
from flux_engine.generator.rows import generate_rows
from flux_engine.stages import pipeline
from tests.fixtures.temporal.bundle import CHAIN, copy_bundle

pytestmark = pytest.mark.integration


def _bundle(tmp_path: Path, name: str = "chain") -> Path:
    return copy_bundle(tmp_path, name, CHAIN)


def _seen(run: pipeline.PipelineResult) -> List[Tuple[str, Any, Any]]:
    return [
        (
            outcome.resolved.expose_id,
            outcome.result,
            None if outcome.dates is None else outcome.dates.as_document(),
        )
        for outcome in run.emits
    ]


def _run(bundle: Path, **options: Any) -> pipeline.PipelineResult:
    return pipeline.execute(bundle, kernel=KERNEL_V2, **options)


@pytest.fixture()
def parents_made(monkeypatch: pytest.MonkeyPatch) -> List[int]:
    """How many parent rows each call that makes them for a child made."""
    made: List[int] = []
    real = datearrays.parent_epochs

    def counting(plan: Any, parent_rows: Any, *args: Any) -> Any:
        made.append(len(parent_rows))
        return real(plan, parent_rows, *args)

    monkeypatch.setattr(datearrays, "parent_epochs", counting)
    return made


@pytest.fixture()
def kept(monkeypatch: pytest.MonkeyPatch) -> List[Tuple[str, int]]:
    """Every table a run keeps, as ``(parent exposeId, rows)``."""
    noted: List[Tuple[str, int]] = []
    real = lifetimes._keep

    def noting(key: Tuple[Any, ...], held: Any) -> None:
        noted.append((key[2], len(held.table.starts)))
        real(key, held)

    monkeypatch.setattr(lifetimes, "_keep", noting)
    return noted


def _without_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lifetimes, "offer", lambda *args, **kwargs: None)


@pytest.mark.usefixtures("memo_check_off")  # the check builds each table found again: a count here
def test_a_child_reads_its_parents_lifetimes_and_makes_no_parent_row_at_one_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    parents_made: List[int],
    kept: List[Tuple[str, int]],
) -> None:
    bundle = _bundle(tmp_path)
    got = _seen(_run(bundle, scale=Decimal(3)))
    assert parents_made == []
    assert sorted({expose_id for expose_id, _ in kept}) == ["account", "customer", "invoice"]

    with monkeypatch.context() as patched:
        _without_tables(patched)
        expected = _seen(_run(bundle, scale=Decimal(3)))
    assert got == expected
    # Before: every child made the parent rows its picks reach for itself.
    assert sum(parents_made) > 0


def test_every_table_found_is_the_one_the_child_would_make(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hits: List[Optional[lifetimes.Lifetimes]] = []
    real = lifetimes.found

    def finding(*args: Any) -> Optional[lifetimes.Lifetimes]:
        table = real(*args)
        hits.append(table)
        return table

    monkeypatch.setattr(lifetimes, "found", finding)
    monkeypatch.setattr(memo_check, "CHECKING", True)
    memo_check.clear_once()
    try:
        checked = _seen(_run(_bundle(tmp_path), scale=Decimal(3)))
    finally:
        memo_check.clear_once()
    assert hits and all(table is not None for table in hits)
    monkeypatch.setattr(memo_check, "CHECKING", False)
    assert checked == _seen(_run(_bundle(tmp_path, "again"), scale=Decimal(3)))


def test_a_shard_keeps_no_lifetimes_and_gives_the_bytes_it_gave(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept: List[Tuple[str, int]]
) -> None:
    bundle = _bundle(tmp_path)
    shards = [_seen(_run(bundle, scale=Decimal(3), shard=(part, 2))) for part in (1, 2)]
    assert kept == []
    with monkeypatch.context() as patched:
        _without_tables(patched)
        assert shards == [_seen(_run(bundle, scale=Decimal(3), shard=(part, 2))) for part in (1, 2)]


@pytest.mark.slow
def test_a_run_with_workers_gives_the_bytes_of_one_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _bundle(tmp_path)
    with_workers = _seen(_run(bundle, scale=Decimal(12), jobs=2))
    one_job = _seen(_run(bundle, scale=Decimal(12), jobs=1))
    with monkeypatch.context() as patched:
        _without_tables(patched)
        without_tables = _seen(_run(bundle, scale=Decimal(12), jobs=2))
    assert with_workers == one_job == without_tables
    run = _run(bundle, scale=Decimal(12), jobs=2)
    processes = {outcome.resolved.expose_id: outcome.processes for outcome in run.emits}
    # The children's slices were made by workers, which keep and read no table of this process.
    assert processes["payment"] > 1


def test_a_run_forgets_its_tables_when_it_ends(tmp_path: Path) -> None:
    _run(_bundle(tmp_path), scale=Decimal(3))
    assert not lifetimes._store()


def _planned(tmp_path: Path) -> Tuple[pipeline.PipelineResult, Dict[str, Any]]:
    run = _run(_bundle(tmp_path), scale=Decimal(3))
    return run, {outcome.resolved.expose_id: outcome.plan for outcome in run.emits}


def test_a_table_is_found_by_the_plans_digest_and_only_under_its_own_root(tmp_path: Path) -> None:
    run, plans = _planned(tmp_path)
    account = plans["account"]
    need = ("a_open", "a_close", "DATE")
    rows = generate_rows(account, root=run.root)
    lifetimes.offer(account, rows, run.root, [need])
    try:
        found = lifetimes.found(account, run.root, *need)
        assert found is not None
        # An equal plan that is another object is found by its digest.
        assert lifetimes.found(replace(account), run.root, *need) is found
        # Another root, another column or another grain finds nothing.
        other: Any = SimpleNamespace(
            digest="sha256:" + "0" * 64, seed_tree_version=run.root.seed_tree_version
        )
        assert lifetimes.found(account, other, *need) is None
        assert lifetimes.found(account, run.root, "a_open", None, "DATE") is None
        assert lifetimes.found(account, run.root, "a_open", "a_close", "TIMESTAMP") is None
        built = lifetimes._built(account, run.root, *need)
        assert memo_check.first_difference(found, built) is None
    finally:
        lifetimes.clear()


def test_no_table_is_kept_for_part_of_an_emit_nor_past_the_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, plans = _planned(tmp_path)
    need = ("a_open", "a_close", "DATE")
    account = plans["account"]
    rows = generate_rows(account, root=run.root)
    try:
        lifetimes.offer(account, rows[:-1], run.root, [need])
        assert not lifetimes._store()

        one_table = 18 * account.rows
        monkeypatch.setattr(lifetimes, "MOST_BYTES", one_table - 1)
        lifetimes.offer(account, rows, run.root, [need])
        assert not lifetimes._store()

        # Room for one table: the newer one drops the older.
        monkeypatch.setattr(lifetimes, "MOST_BYTES", one_table)
        lifetimes.offer(account, rows, run.root, [need])
        assert lifetimes.found(account, run.root, *need) is not None
        lifetimes.offer(account, rows, run.root, [("a_open", None, "DATE")])
        assert lifetimes.found(account, run.root, *need) is None
        assert lifetimes.found(account, run.root, "a_open", None, "DATE") is not None
        assert sum(held.table.nbytes for held in lifetimes._store().values()) <= one_table
    finally:
        lifetimes.clear()


def test_a_table_holds_eighteen_bytes_a_parent_row() -> None:
    rows = 1000
    table = lifetimes.Lifetimes(
        np.zeros(rows, dtype=np.int64),
        np.zeros(rows, dtype=bool),
        np.zeros(rows, dtype=np.int64),
        np.zeros(rows, dtype=bool),
    )
    assert table.nbytes == 18 * rows
    assert lifetimes.MOST_BYTES // 18 > 3_700_000


def test_the_children_of_each_parent_ask_for_the_columns_they_read(tmp_path: Path) -> None:
    _, plans = _planned(tmp_path)
    assert lifetimes.wanted(plan for plan in plans.values() if plan is not None) == {
        "customer": (("cu_start", "cu_end", "DATE"),),
        "account": (("a_open", "a_close", "DATE"),),
        "invoice": (("i_issued", None, "TIMESTAMP"),),
    }


def test_a_parent_the_column_path_refuses_gives_its_child_the_table_its_rows_give(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.generator import rows as rows_module

    bundle = _bundle(tmp_path)
    real = rows_module.generate_rows_at
    offering = lifetimes.offer

    def refusing(plan: Any, numbers: Any, **kwargs: Any) -> Any:
        return None if plan.expose.expose_id == "account" else real(plan, numbers, **kwargs)

    # The child's own way of making account rows is the rows' path, as for a parent with a
    # weighted foreign key; the table of the rows the emit made is the same table.
    monkeypatch.setattr(rows_module, "generate_rows_at", refusing)
    monkeypatch.setattr(memo_check, "CHECKING", True)
    memo_check.clear_once()
    try:
        checked = _seen(_run(bundle, scale=Decimal(3)))
    finally:
        memo_check.clear_once()
    monkeypatch.setattr(memo_check, "CHECKING", False)
    _without_tables(monkeypatch)
    assert checked == _seen(_run(bundle, scale=Decimal(3)))

    (tmp_path / "again").mkdir()
    run, plans = _planned(tmp_path / "again")
    account = plans["account"]
    need = ("a_open", "a_close", "DATE")
    offering(account, generate_rows(account, root=run.root), run.root, [need])
    try:
        found = lifetimes.found(account, run.root, *need)
        built = lifetimes._built(account, run.root, *need)
        assert found is not None and built is not None
        assert memo_check.first_difference(found, built) is None
    finally:
        lifetimes.clear()
