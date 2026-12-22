# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The store a per-run table is kept in, noted for a pool's workers and handed to them.

What is pinned: a table is built once and found after; a store that is full is emptied before it
takes another; while a recording is open every table returned is noted, found or built; a table a
process was handed is found before one is built, and only a build counts as one; the memo check
builds a handed table again and compares; a table handed to a process is kept in its own store after the first lookup; a recording notes only
what its own thread returned; the run's end forgets what was handed; and a recording notes tables
only up to a total budget of pickled bytes, so the tables a pool hands to every worker stay bounded
however many a run reads. A table over the budget is still returned and kept by its own store, and
a worker works it out as it always did.
"""

from __future__ import annotations

import pickle
import threading
from typing import Any, Dict, Iterator, List, Optional, Tuple

import numpy as np
import pytest

from flux_engine.generator import handover, memo_check
from flux_engine.generator.rows import clear_memos

pytestmark = pytest.mark.unit

MEMO = "test tables"


@pytest.fixture(autouse=True)
def _nothing_handed(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(handover, "_BUILT", {})
    monkeypatch.setattr(memo_check, "CHECKING", False)
    handover.clear()
    yield
    handover.clear()


def _builder(value: Any, calls: List[int]) -> Any:
    def build() -> Any:
        calls.append(1)
        return value

    return build


def test_a_table_is_built_once_and_found_after() -> None:
    held: Dict[Tuple[Any, ...], Any] = {}
    calls: List[int] = []

    first = handover.table(MEMO, held, 4, ("a",), _builder([1, 2], calls))
    again = handover.table(MEMO, held, 4, ("a",), _builder([9], calls))

    assert first is again and calls == [1]
    assert handover.builds() == {MEMO: 1}


def test_a_full_store_is_emptied_before_it_takes_another() -> None:
    held: Dict[Tuple[Any, ...], Any] = {}
    handover.table(MEMO, held, 2, ("a",), lambda: "a")
    handover.table(MEMO, held, 2, ("b",), lambda: "b")
    handover.table(MEMO, held, 2, ("c",), lambda: "c")

    assert held == {("c",): "c"}


def test_a_recording_notes_every_table_returned_built_or_found() -> None:
    held: Dict[Tuple[Any, ...], Any] = {("kept",): "old"}
    with handover.recording() as tables:
        handover.table(MEMO, held, 4, ("kept",), lambda: "rebuilt")
        handover.table(MEMO, held, 4, ("new",), lambda: "new")
    handover.table(MEMO, held, 4, ("after",), lambda: "after")

    assert tables == {MEMO: {("kept",): "old", ("new",): "new"}}


def test_a_handed_table_is_found_before_one_is_built() -> None:
    handover.seed({MEMO: {("a",): "handed"}})
    calls: List[int] = []

    found = handover.table(MEMO, {}, 4, ("a",), _builder("built", calls))
    other = handover.table(MEMO, {}, 4, ("b",), _builder("built", calls))

    assert (found, other) == ("handed", "built")
    assert calls == [1] and handover.builds() == {MEMO: 1}


def test_the_memo_check_builds_a_handed_table_again_and_compares(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(memo_check, "CHECKING", True)
    handover.seed({MEMO: {("a",): (1, 2)}})

    with pytest.raises(memo_check.MemoKeyMismatch, match="handed test tables"):
        handover.table(MEMO, {}, 4, ("a",), lambda: (1, 3))


def test_the_end_of_a_run_forgets_what_was_handed() -> None:
    handover.seed({MEMO: {("a",): "handed"}})
    clear_memos()

    assert handover.table(MEMO, {}, 4, ("a",), lambda: "built") == "built"


def test_a_handed_table_is_kept_by_the_process_after_its_first_lookup() -> None:
    handover.seed({MEMO: {("a",): "handed"}})
    held: Dict[Tuple[Any, ...], Any] = {}

    handover.table(MEMO, held, 4, ("a",), lambda: "built")
    handover.clear()

    assert held == {("a",): "handed"}
    assert handover.table(MEMO, held, 4, ("a",), lambda: "built") == "handed"
    assert handover.builds() == {}


def test_a_recording_notes_only_the_tables_its_own_thread_returned() -> None:
    held: Dict[Tuple[Any, ...], Any] = {}
    other_started, other_done = threading.Event(), threading.Event()

    def other_run() -> None:
        other_started.set()
        handover.table(MEMO, {}, 4, ("other",), lambda: "other")
        other_done.set()

    with handover.recording() as tables:
        thread = threading.Thread(target=other_run)
        thread.start()
        other_started.wait()
        other_done.wait()
        thread.join()
        handover.table(MEMO, held, 4, ("mine",), lambda: "mine")

        # A second recording in the other thread does not end this one.
        def other_recording() -> None:
            with handover.recording():
                handover.table(MEMO, {}, 4, ("inner",), lambda: "inner")

        again = threading.Thread(target=other_recording)
        again.start()
        again.join()
        handover.table(MEMO, held, 4, ("after",), lambda: "after")

    assert tables == {MEMO: {("mine",): "mine", ("after",): "after"}}


def _text(size: int) -> Any:
    """A table that pickles to a little over *size* bytes."""
    return lambda: "x" * size


def test_a_recording_notes_tables_only_up_to_a_total_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(handover, "MOST_HANDED_BYTES", 1_000)
    held: Dict[Tuple[Any, ...], Any] = {}

    with handover.recording() as tables:
        for name, size in (("a", 400), ("b", 400), ("c", 400), ("d", 100)):
            handover.table(MEMO, held, 8, (name,), _text(size))

    assert set(tables[MEMO]) == {("a",), ("b",), ("d",)}, "c does not fit; the smaller d still does"


def test_a_table_over_the_budget_is_still_returned_and_kept_by_its_own_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(handover, "MOST_HANDED_BYTES", 100)
    held: Dict[Tuple[Any, ...], Any] = {}

    with handover.recording() as tables:
        found = handover.table(MEMO, held, 4, ("big",), _text(500))

    assert found == "x" * 500 and held == {("big",): found}
    assert tables == {}


def test_a_table_returned_again_is_not_measured_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(handover, "MOST_HANDED_BYTES", 300)
    measured: List[Any] = []
    real = handover._pickled_size

    def counting(value: Any) -> Optional[int]:
        measured.append(value)
        return real(value)

    monkeypatch.setattr(handover, "_pickled_size", counting)
    held: Dict[Tuple[Any, ...], Any] = {}

    with handover.recording():
        for _ in range(3):
            handover.table(MEMO, held, 4, ("fits",), _text(100))
            handover.table(MEMO, held, 4, ("big",), _text(500))

    assert len(measured) == 2, "each table is measured once, noted or not"


def test_each_recording_has_a_budget_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(handover, "MOST_HANDED_BYTES", 500)

    with handover.recording() as first:
        handover.table(MEMO, {}, 4, ("a",), _text(400))
    with handover.recording() as second:
        handover.table(MEMO, {}, 4, ("a",), _text(400))

    assert first == second == {MEMO: {("a",): "x" * 400}}


def test_a_table_that_cannot_be_pickled_is_not_handed() -> None:
    held: Dict[Tuple[Any, ...], Any] = {}

    with handover.recording() as tables:
        found = handover.table(MEMO, held, 4, ("hook",), lambda: (lambda: None))

    assert callable(found) and held == {("hook",): found}
    assert tables == {}, "a pool cannot pickle it, so it is left out here and each worker builds it"


def test_a_value_is_afforded_out_of_the_budget_the_tables_share(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(handover, "MOST_HANDED_BYTES", 1_000)

    with handover.recording() as tables:
        handover.table(MEMO, {}, 4, ("a",), _text(400))
        fits = handover.afford("x" * 400)
        too_much = handover.afford("x" * 400)
        handover.table(MEMO, {}, 4, ("b",), _text(100))

    assert (fits, too_much) == (True, False)
    assert set(tables[MEMO]) == {("a",), ("b",)}


def test_a_value_is_afforded_when_no_recording_is_open() -> None:
    assert handover.afford("x" * 100_000_000)


@pytest.mark.parametrize("shape", [(1_000,), (200_000,), (500, 500)])
def test_an_array_is_counted_at_the_size_it_pickles_to(shape: Tuple[int, ...]) -> None:
    """A large array reaches the pickler's file as a buffer, not as bytes, and counts all the same."""
    array = np.zeros(shape)

    assert handover._pickled_size(array) == len(pickle.dumps(array, pickle.HIGHEST_PROTOCOL))


def test_a_large_array_does_not_fit_a_small_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(handover, "MOST_HANDED_BYTES", 1_000_000)
    held: Dict[Tuple[Any, ...], Any] = {}

    with handover.recording() as tables:
        handover.table(MEMO, held, 4, ("big",), lambda: np.zeros(500_000))
        handover.table(MEMO, held, 4, ("small",), lambda: np.zeros(1_000))

    assert set(tables[MEMO]) == {("small",)}


class _Refuses:
    """A value whose pickling raises what a pickler can raise besides a pickling error."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def __reduce__(self) -> Any:
        raise self.error


@pytest.mark.parametrize(
    "error", [ValueError("no"), NotImplementedError("no"), OverflowError("no")]
)
def test_a_table_that_cannot_be_measured_is_returned_and_not_handed(
    error: Exception,
) -> None:
    with handover.recording() as tables:
        found = handover.table(MEMO, {}, 4, ("odd",), lambda: _Refuses(error))

    assert isinstance(found, _Refuses) and tables == {}


def test_a_table_nested_past_the_picklers_depth_is_returned_and_not_handed() -> None:
    def build() -> Any:
        deep: Any = ()
        for _ in range(200_000):
            deep = (deep,)
        return deep

    with handover.recording() as tables:
        found = handover.table(MEMO, {}, 4, ("deep",), build)

    assert found is not None and tables == {}


def test_a_value_that_cannot_be_measured_is_not_afforded_and_costs_nothing() -> None:
    with handover.recording():
        assert not handover.afford(lambda: None)
        assert handover.afford("x" * 100)
