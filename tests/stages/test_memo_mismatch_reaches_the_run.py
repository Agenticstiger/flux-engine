# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A memo whose key misses an input stops a checked run, on the column paths too.

With ``FLUX_CHECK_MEMOS`` set, a hit on a memo builds the value again and a difference raises
:class:`~flux_engine.generator.memo_check.MemoKeyMismatch` (``tests/generator/test_memo_check.py``).
The column paths of the generator (a slice of rules set on arrays, rows made together, a column
pass, a read ahead of parent rows, a table of a parent's values) take whatever error they meet as
a reason to leave the slice to the rows' path, which raises what it always raised. A mismatch is
no such error: it is a defect of the engine, and it must reach the run. Each of those places is
given a mismatch here, and a run is given a memo table that differs each time it is built.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.core.kernels import KERNEL_V2
from flux_engine.generator import columns, handover, memo_check, relations, rows, rules
from flux_engine.generator.memo_check import MemoKeyMismatch
from flux_engine.stages import pipeline
from tests.fixtures.temporal.bundle import CHAIN, copy_bundle

pytestmark = pytest.mark.integration


def _mismatch(*args: Any, **kwargs: Any) -> Any:
    raise MemoKeyMismatch("the test memo memo kept a value its key does not determine")


@pytest.fixture(scope="module")
def chain(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    run = pipeline.execute(
        copy_bundle(tmp_path_factory.mktemp("chain"), "chain", CHAIN),
        kernel=KERNEL_V2,
        scale=Decimal(3),
    )
    plans = {outcome.resolved.expose_id: outcome.plan for outcome in run.emits}
    return {"root": run.root, "plans": plans}


def _cells(chain: Dict[str, Any], expose_id: str) -> Any:
    plan = chain["plans"][expose_id]
    return plan, rows.generate_rows(replace(plan, rules=None), root=chain["root"])


def test_apply_rules_lets_a_mismatch_of_the_array_path_through(
    chain: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, cells = _cells(chain, "invoice")
    monkeypatch.setattr(rules, "_apply_on_arrays", _mismatch)
    with pytest.raises(MemoKeyMismatch):
        rules.apply_rules(plan, cells, 0, chain["root"])


def test_apply_rules_at_lets_a_mismatch_of_the_array_path_through(
    chain: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, cells = _cells(chain, "invoice")
    monkeypatch.setattr(rules, "_apply_on_arrays", _mismatch)
    with pytest.raises(MemoKeyMismatch):
        rules.apply_rules_at(plan, cells, list(range(len(cells))), chain["root"])


def test_generate_rows_at_lets_a_mismatch_through(
    chain: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(columns, "column_rows_at", _mismatch)
    with pytest.raises(MemoKeyMismatch):
        rows.generate_rows_at(chain["plans"]["account"], [0, 2, 5], root=chain["root"])


def test_the_column_pass_lets_a_mismatch_through(
    chain: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(columns, "_chunk", _mismatch)
    with pytest.raises(MemoKeyMismatch):
        rows.generate_row_slice(chain["plans"]["customer"], 0, 5, root=chain["root"])


def test_a_read_ahead_of_parent_rows_lets_a_mismatch_through(
    chain: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = chain["plans"]["invoice"]
    assert relations.followed_relationships(plan)
    monkeypatch.setattr(relations.RelationReader, "parents_ahead", _mismatch)
    with pytest.raises(MemoKeyMismatch):
        relations.make_parents_ahead(plan, [0, 1, 2], relations.RelationReader(chain["root"]))


def test_making_a_parent_whole_lets_a_mismatch_through(
    chain: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rows, "generate_row_slice", _mismatch)
    with pytest.raises(MemoKeyMismatch):
        relations.RelationReader(chain["root"])._keep_whole(
            chain["plans"]["account"], relations._Finals()
        )


def test_a_table_of_a_parents_values_lets_a_mismatch_through(
    chain: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(relations.RelationReader, "_view_batch", _mismatch)
    monkeypatch.setattr(relations.RelationReader, "_prefetch_view", lambda *args: None)
    reader = relations.RelationReader(chain["root"])
    relations._VIEW_TABLES.clear()
    with pytest.raises(MemoKeyMismatch):
        reader.prime_views(chain["plans"]["invoice"])


def _a_run_with_a_table_that_differs_each_time_it_is_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checking: bool
) -> List[int]:
    held: Dict[Any, Any] = {}
    built: List[int] = []

    def build() -> Any:
        built.append(1)
        return (len(built),)

    reading = relations.RelationReader.parent_rows_at

    def parent_rows_at(self: Any, *args: Any) -> Any:
        handover.table("array path test tables", held, 4, ("table",), build)
        return reading(self, *args)

    monkeypatch.setattr(relations.RelationReader, "parent_rows_at", parent_rows_at)
    monkeypatch.setattr(memo_check, "CHECKING", checking)
    pipeline.execute(copy_bundle(tmp_path, "chain", CHAIN), kernel=KERNEL_V2, scale=Decimal(3))
    return built


def test_a_table_its_key_does_not_determine_stops_a_checked_run_on_the_array_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(MemoKeyMismatch, match="array path test tables memo"):
        _a_run_with_a_table_that_differs_each_time_it_is_built(tmp_path, monkeypatch, True)


def test_the_same_table_gives_a_run_with_the_check_off_its_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = _a_run_with_a_table_that_differs_each_time_it_is_built(tmp_path, monkeypatch, False)
    # Found on every later read, and built again by nothing: only the check builds a table twice.
    assert built == [1]
