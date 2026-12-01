# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run forgets the counted layouts, the pairings and the entities per parent it worked out.

Each is kept under a key that holds everything its build reads, and the memos are bounded, so one
left over would not change a byte. A long-lived process still holds none of them between runs, as
it holds no history layout: a second run in one process starts with all three empty. With
``FLUX_CHECK_MEMOS`` on, a run gives the bytes it gives with the check off.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

from flux_engine.core.kernels import KERNEL_V2
from flux_engine.generator import associations, history, memo_check, relations
from flux_engine.stages import pipeline
from flux_engine.stages.plan import _association_entry

from .conftest import REPO_ROOT
from .test_associations_run import _bundle as association_bundle

pytestmark = pytest.mark.integration

_FIXTURES = REPO_ROOT / "tests" / "fixtures"


def _sizes() -> Dict[str, int]:
    return {
        "counted layouts": len(relations._LAYOUTS),
        "pairings": len(associations._PAIRINGS),
        "entities per parent": len(history._OUTERS),
    }


@pytest.fixture(scope="module")
def bundles(tmp_path_factory: pytest.TempPathFactory) -> List[Path]:
    return [
        association_bundle(tmp_path_factory.mktemp("pairings"), "association"),
        _FIXTURES / "counts-invoices",
        _FIXTURES / "history-fleet",
    ]


def _observed(monkeypatch: pytest.MonkeyPatch) -> Dict[str, List[Dict[str, int]]]:
    """The sizes of the three memos as each run starts and just before its memos are cleared."""
    seen: Dict[str, List[Dict[str, int]]] = {"start": [], "end": []}
    original = pipeline._memos_for_one_run

    @contextmanager
    def observed() -> Iterator[None]:
        seen["start"].append(_sizes())
        with original():
            try:
                yield
            finally:
                seen["end"].append(_sizes())

    monkeypatch.setattr(pipeline, "_memos_for_one_run", observed)
    return seen


def test_a_second_run_in_one_process_starts_with_the_three_memos_empty(
    bundles: List[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _observed(monkeypatch)
    for _ in range(2):
        for bundle in bundles:
            pipeline.execute(bundle, kernel=KERNEL_V2)
            assert _sizes() == dict.fromkeys(_sizes(), 0)
    assert all(sizes == dict.fromkeys(sizes, 0) for sizes in seen["start"][1:])
    for name in _sizes():
        assert any(sizes[name] for sizes in seen["end"]), f"no run filled the {name}"


def test_the_plan_stage_reads_the_pairings_the_run_handed_over(
    bundles: List[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run clears its pairings as it ends; the plan's report and notes read the ones it handed over."""
    built: List[int] = []
    original = associations.pair_layout
    monkeypatch.setattr(
        associations, "pair_layout", lambda *a, **k: built.append(1) or original(*a, **k)
    )
    result = pipeline.execute(bundles[0], kernel=KERNEL_V2)
    during = len(built)
    assert during >= 1 and result.pairings
    pipeline.advice_notes(result)
    entries = [_association_entry(o, result.root, result.pairings) for o in result.emits]
    assert any("association" in entry for entry in entries)
    assert len(built) == during, "the plan stage worked a pairing out again"


def _bytes(outcome: Any) -> Dict[str, bytes]:
    return {emit.expose.expose_id: emit.writer.stream_bytes() for emit in outcome.emits}


def test_a_run_forgets_the_hits_the_check_marked(
    bundles: List[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check holds the objects behind each hit it checked once; a run lets them all go."""
    monkeypatch.setattr(memo_check, "CHECKING", True)
    monkeypatch.setattr(memo_check, "_ONCE", {})
    held = object()
    memo_check.check_hit("rows", (1,), lambda: (1,), once_for=(held,))
    assert memo_check._ONCE
    pipeline.execute(bundles[0], kernel=KERNEL_V2)
    assert memo_check._ONCE == {}


def test_the_check_on_gives_the_bytes_the_check_off_gives(
    bundles: List[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    built: Dict[bool, List[Dict[str, bytes]]] = {}
    for checking in (False, True):
        monkeypatch.setattr(memo_check, "CHECKING", checking)
        built[checking] = [_bytes(pipeline.execute(bundle, kernel=KERNEL_V2)) for bundle in bundles]
    assert built[True] == built[False]
